# Windows walkthrough

Start with one well-separated subject. A three-quarter angle with even lighting is a useful first test. A clean alpha channel can also help isolate the subject.

1. Open **Set up Dispersed.bat**. Enter the public IPv4 for the network you are using and your Compute Consumer API key pair. Setup checks the connection without submitting a job. If your address changes, rerun setup. To replace the API key, run `& '.\Set up Dispersed.bat' -ReplaceKey` from PowerShell.
2. Copy one image into `inbox`. Open **Preview Inbox.bat** to verify the file and hourly ceiling.
3. Open **Run Dispersed.bat**. Watch for the GPU quote, job ID, upload, verified exports, and confirmed shutdown. Startup and transfer times vary. Fresh workers install the pinned runtime dependencies and fetch the pinned weights.
4. Open the batch folder in `output`. The PLY and SPLAT carry the Gaussian scene. The WebP is the processed image that went into the model. Originals with verified outputs move to `completed`. Images without verified exports are returned to `inbox` or held under `processing` if returning them would overwrite a file.
5. Open the PLY in a Gaussian splat viewer such as [SuperSplat](https://superspl.at/editor). Check the silhouette and rotate to the side and back. A single image leaves hidden surfaces to inference. Review the angles your shot needs.
6. Check that the job and worker are terminal. The Dispersed Console has the final charge. If the launcher was interrupted, use **Stop Dispersed.bat** or cancel from the Console.

## Preset

| Setting | Value |
| --- | --- |
| Gaussians | 393,216 |
| Guidance | 4.5 |
| Steps | 20 |
| Shift | 3.0 |
| Erosion radius | 1 |
| Seed | 42 |

## Troubleshooting

| What you see | What to do |
| --- | --- |
| Preview finds no images | Copy a supported file into `inbox`. |
| Worker starts but SSH fails | Confirm shutdown, then update your public IPv4 in setup. A VPN or network change can change this address. |
| Some files came back | Read the worker log in `processing`. Fix or retry the items returned to `inbox`. |
| The PC disconnected mid-run | Check the job in the Console or run **Stop Dispersed.bat** after reconnecting. |
| The Console says Completed | Confirm the local exports too. The Console may mark a manually stopped job Completed. |
