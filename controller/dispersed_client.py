"""Dispersed job lifecycle and SSH transport for creative pipeline adapters."""

import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID


API = "https://api.dispersed.com"
TERMINAL = {"COMPLETED", "CANCELLED", "FAILED"}
SSH_RECIPE = "019c6e12-aa90-4569-8b74-e6d558c72e05"
SSH_IMAGE = "dispersednetwork/pytorch-pytorch:2.7.1-cuda12.8-cudnn9-runtime"


class DispersedError(RuntimeError):
    pass


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        return None


def signed_request(method, path, query, body, public_key, secret_key, timestamp=None, nonce=None):
    query_string = urlencode(sorted(query.items()), quote_via=quote)
    payload = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode() if body is not None else b""
    timestamp = timestamp or str(time.time_ns() // 1_000_000)
    nonce = nonce or secrets.token_hex(16)
    message = "|".join((public_key, timestamp, nonce, method, path, query_string, hashlib.sha256(payload).hexdigest()))
    signature = hmac.new(secret_key.encode(), message.encode(), hashlib.sha256).hexdigest()
    headers = {"X-API-Key": public_key, "X-Time": timestamp, "X-Nonce": nonce, "X-Signature": signature,
               "Accept": "application/json", "Content-Type": "application/json"}
    url = API + path + ("?" + query_string if query_string else "")
    return Request(url, data=payload if body is not None else None, headers=headers, method=method)


class Dispersed:
    def __init__(self, public_key, secret_key):
        self.public_key = public_key
        self.secret_key = secret_key
        self.opener = build_opener(RejectRedirect())

    def request(self, method, path, query=None, body=None):
        request = signed_request(method, path, query or {}, body, self.public_key, self.secret_key)
        try:
            with self.opener.open(request, timeout=25) as response:
                return json.load(response)
        except HTTPError as error:
            raise DispersedError(f"Dispersed returned HTTP {error.code} for {method} {path}.") from None

    def quote(self, vram, rate_limit, gpu_label, *, ram=16, storage=24, region_code=None):
        filters = {
            "filter[min_gpu_count]": 1, "filter[max_gpu_count]": 1,
            "filter[min_vram_gb]": vram, "filter[min_ram_gb]": ram,
            "filter[min_storage_gb]": storage, "filter[max_hourly_rate_usd]": rate_limit,
            "filter[workload_image]": SSH_IMAGE.split(":", 1)[0],
            "filter[workload_tag]": SSH_IMAGE.split(":", 1)[1], "limit": 50,
        }
        if gpu_label:
            filters["filter[gpu_name]"] = gpu_label
        choices = self.request("GET", "/v1/compute/offers", filters)["data"]
        choices = [
            offer for offer in choices
            if offer["availability"]["available_count"] > 0
            and offer["hardware_summary"]["gpu_count"] == 1
            and offer["hardware_summary"].get("gpu_registry_uuid")
            and (region_code is None or offer["region_code"] == region_code)
            and 0 <= offer["pricing"]["hourly_rate_usd"] <= rate_limit
        ]
        if not choices:
            raise DispersedError(f"No matching single-GPU offer at or below EUR {rate_limit:.2f}/hour.")
        return min(choices, key=lambda offer: offer["pricing"]["hourly_rate_usd"])

    def create(self, title, offer, public_ssh_key, allowed_ips, *, ram=16, storage=24):
        hardware = offer["hardware_summary"]
        parameters = {"sshkey": public_ssh_key, "allowed_ips": allowed_ips}
        return self.request("POST", f"/v1/job-recipes/{SSH_RECIPE}/cook", body={
            "title": title, "task": "PERSISTENT",
            "min_gpu_count": 1, "max_gpu_count": 1, "max_node_count": 1,
            "gpu_registry_uuid": str(UUID(hardware["gpu_registry_uuid"])),
            "min_vram_gb": hardware["min_gpu_vram_gib"],
            "min_ram_gb": ram, "min_storage_gb": storage,
            "allowed_region_codes": [offer["region_code"]],
            "max_timeout_assign_ms": 300_000, "max_timeout_start_ms": 600_000,
            "parameters": {"type": "docker", "parameters": parameters},
        })

    def job(self, job_id):
        return self.request("GET", f"/v1/jobs/{UUID(job_id)}")

    def find(self, title):
        jobs = self.request("GET", "/v1/jobs", {"filter[title]": title, "limit": 2})["data"]
        return [job for job in jobs if job.get("title") == title]

    def runs(self, job_id):
        return self.request("GET", "/v1/job-runs", {"filter[job_uuid]": str(UUID(job_id)), "limit": 20})["data"]

    def ready_run(self, job_id, deadline, rate_limit):
        previous = None
        while time.monotonic() < deadline:
            job = self.job(job_id)
            if job["status"] in TERMINAL:
                raise DispersedError(f"Job ended before SSH was ready ({job['status']}).")
            for run in self.runs(job_id):
                if run["status"] in TERMINAL:
                    continue
                if run["uuid"] != previous:
                    print(f"Dispersed run {run['uuid']}", flush=True)
                    previous = run["uuid"]
                for name in ("hourly_rate_usd", "prep_hourly_rate_usd"):
                    rate = run.get(name)
                    if rate is not None and rate > rate_limit:
                        raise DispersedError(f"Assigned rate EUR {rate:.3f}/hour exceeds the configured ceiling.")
                endpoint = ssh_endpoint(run)
                if run["status"] == "RUNNING" and endpoint and run.get("hourly_rate_usd") is not None:
                    return run, endpoint
            time.sleep(5)
        raise TimeoutError("Timed out waiting for Dispersed to start.")

    def stop(self, job_id, reason):
        last_error = None
        for _ in range(6):
            try:
                job = self.job(job_id)
                active = [run for run in self.runs(job_id) if run["status"] not in TERMINAL]
                if job["status"] in TERMINAL and not active:
                    return
                if job["status"] not in TERMINAL:
                    try:
                        self.request("PUT", f"/v1/jobs/{UUID(job_id)}/cancel", body={"reason": reason})
                    except (DispersedError, OSError) as error:
                        last_error = error
                for run in active:
                    if run["status"] != "CANCELLING":
                        try:
                            self.request("PUT", f"/v1/job-runs/{UUID(run['uuid'])}/cancel", body={"reason": reason})
                        except (DispersedError, OSError) as error:
                            last_error = error
            except (DispersedError, OSError) as error:
                last_error = error
            time.sleep(3)
        raise DispersedError(f"Could not verify GPU shutdown for {job_id}. Check the Dispersed console.") from last_error

    def cost(self, run_id):
        return self.request("GET", f"/v1/job-runs/{UUID(run_id)}/cost-summary")


def ssh_endpoint(run):
    ports = run.get("node_urls") or []
    tcp = [port for port in ports if port["protocol"].lower() in {"tcp", "ssh"} and not port.get("tls")]
    marked = [port for port in tcp if port["protocol"].lower() == "ssh" or "ssh" in (port.get("description") or "").lower()]
    candidates = marked or tcp
    if len(candidates) != 1:
        return None
    candidate = candidates[0]
    host = candidate["hostname"]
    port = candidate["port"]
    if not re.fullmatch(r"[A-Za-z0-9.-]+\.proxy\.dispersed\.com", host) or not isinstance(port, int) or not 0 < port < 65536:
        raise DispersedError("The assigned SSH endpoint has an unexpected hostname or port.")
    return host, port


class SSH:
    def __init__(self, endpoint, key, workdir, timeout, *, username="duser"):
        host, self.port = endpoint
        if not re.fullmatch(r"[a-z_][a-z0-9_-]*", username):
            raise DispersedError("Invalid SSH username.")
        self.target = f"{username}@{host}"
        self.workdir = Path(workdir)
        self.timeout = timeout
        self.environment = {name: value for name, value in os.environ.items() if not name.upper().startswith("DISPERSED_")}
        self.options = ["-F", "none", "-i", str(key), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                        "-o", "StrictHostKeyChecking=accept-new", "-o", "UserKnownHostsFile=known_hosts",
                        "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes",
                        "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"]

    def command(self, command, limit=35, output=None):
        return subprocess.run(["ssh", *self.options, "-p", str(self.port), self.target, command],
                              cwd=self.workdir, env=self.environment, check=True, timeout=min(limit, self.timeout()),
                              stdout=output if output else subprocess.PIPE, stderr=subprocess.PIPE).stdout

    def upload(self, files, remote):
        subprocess.run(["scp", *self.options, "-P", str(self.port), *map(str, files), f"{self.target}:{remote}/"],
                       cwd=self.workdir, env=self.environment, check=True, timeout=self.timeout())
