# Testing with two laptops in different places

Setup for the first real-GPU test:

| Laptop | Role | Needs |
|---|---|---|
| **This laptop** (no GPU) | Runs the server and is the "student" who books the GPU in a browser | Python 3.10+, this repository (Node.js only if `web/dist` is missing) |
| **GPU laptop** (NVIDIA RTX A1000) | Shares its GPU (the "lab PC") | Windows, the NVIDIA driver, internet. Nothing else: the setup installs Python if needed |

The two laptops can be on different networks in different places. Neither needs a router or firewall
change. The server laptop opens a free Cloudflare tunnel, which gives it a public `https://` address.
The GPU laptop only ever connects **out** to that address, the same way a browser opens a website.

```
GPU laptop (agent) --outbound HTTPS/WebSocket--> https://xxxx.trycloudflare.com --> this laptop (server)
                                                          ^
                          browser on this laptop (or anywhere) --+
```

## 1. Start the server on this laptop

Double-click **`start-server.cmd`** in the project folder. On the first run it does three things:
1. Creates the Python environment.
2. Downloads `cloudflared`, one time, about 40 MB.
3. Opens the tunnel.

It then prints something like:

```
  Open this link (sign in with any email; the key is filled in for you):
      https://brave-fox-1234.trycloudflare.com/?key=obrW9cerlrUHb8t1
  Test key : obrW9cerlrUHb8t1   (people without it cannot sign in)
```

and opens the link in your browser. Keep this window open. Closing it stops the server.

- **Who can sign in?** Anyone with the **test key** can sign in with any email address. While
  testing, every address counts as a university member. Without the key nobody can sign in, even
  though the address is public. Share the key only with testers.
- **The address changes every time** you restart `start-server.cmd`. If that happens, see section 5.

## 2. Make a setup link for the GPU laptop

Choose either path. Both give the same setup link.

- **As the laptop's owner** (the normal way): sign in, open **Share a GPU**, type a name such as
  "RTX A1000 laptop", leave **Also install PyTorch and JupyterLab** ticked, and click
  **Make setup link**. The laptop becomes yours: you set when it is shared, its price, and you
  can pause it. You earn 70 % of what others pay for it.
- **As a lab admin** (university lab PCs): sign in, choose **Lab admin** under *Try it as*, open
  **Admin > Lab PCs > Add a lab PC**, and click **Create setup link**.

Either way:
1. The page shows two things. Send one of them to the GPU laptop, for example by WhatsApp or email, or open the page on that laptop itself:
   - a **link** that downloads `Join-CampusGPU.cmd`, or
   - a **one-line PowerShell command**.

Leave the page open. It changes to *"... has joined the pool. GPUs: RTX A1000 ..."* by itself once the GPU laptop connects.

## 3. On the GPU laptop

1. Check the NVIDIA driver: open PowerShell and type `nvidia-smi`. It should list the RTX A1000.
   If it doesn't, install the driver from nvidia.com/drivers first.
2. Either open the link and double-click the downloaded `Join-CampusGPU.cmd`, or paste the command
   into PowerShell. Click **Yes** when Windows asks for administrator rights. If Edge or Windows
   SmartScreen warns about the file, choose *Keep* / *More info > Run anyway*. The file is a short
   text script, so you can right-click > *Edit* to read it first.
3. The window shows each step:
   - Server reachable
   - GPU found
   - Python (installed with winget if missing)
   - Agent installed
   - PyTorch + JupyterLab (the slow part, 10-20 minutes, about 3 GB)
   - Enrolled
   - Background task registered
   - Laptop kept awake on AC power
   - **"Done: this PC is now part of the GPU pool"**

The agent now starts automatically at every boot, before anyone logs in. It runs as a separate
non-admin Windows account (`campusgpu`), so code from the job never has admin rights.

**Keep the GPU laptop plugged in.** The setup turns off sleep on AC power and makes closing the
lid do nothing on AC power, because a sleeping laptop cannot share its GPU. On battery, Windows
still sleeps as usual.

## 4. Use the GPU from this laptop (the end-user view)

1. Open the link from step 1. You can sign in as a normal user with another email, without choosing
   a role.
2. On **GPU pool**, the GPU laptop appears with its RTX A1000. Click **Open JupyterLab** in
   *Need a GPU right now?*.
3. The session page opens, and within a minute JupyterLab opens in the browser. It runs on the
   GPU laptop, reached through the server. Try:

   ```python
   import torch
   print(torch.cuda.is_available(), torch.cuda.get_device_name(0))
   x = torch.randn(8000, 8000, device="cuda"); print((x @ x).sum().item())
   ```

4. Or use **Book a GPU** to upload a `.py` file and run it unattended. Output streams live, and the
   results are a zip download.
5. Click **Release** when you are done. The unused 15-minute blocks are refunded.

### Things worth trying for the report

| Test | What should happen |
|---|---|
| Turn Wi-Fi off on the GPU laptop for 10 s, then on | Shown offline after about 20 s. The job keeps running and nothing is lost (grace period 45 s) |
| Turn Wi-Fi off for 2 minutes during a job | The job ends as *Lab PC went offline* with a refund. Once Wi-Fi is back, the agent stops the leftover process |
| Close `start-server.cmd` during a job | The GPU laptop keeps the job running and stops it at its end time by itself |
| Run a game or `nvidia-smi`-heavy load on the GPU laptop | The GPU shows *In use at the PC*, and new bookings avoid it |
| Book while the GPU is busy | The request is queued with an expected start time |
| Open JupyterLab and leave it idle for 20 min | A warning with a release time and an *I'm still using it* button. After 30 min the session is released and the unused time refunded (Admin > Settings changes the minutes) |
| On *Share a GPU*, share only from now + 1 h | The GPU shows *Not shared at this hour*, the timeline shows hatched hours, and a new request waits until the hours start |
| *Book* > Try several settings in parallel, with `examples/sweep_train.py` | One job per line, each on its own GPU, all at the same time. *Download all results* gets every run |
| Reboot the GPU laptop | It comes back online by itself, without anyone logging in |

## 5. If the server address changed

After restarting `start-server.cmd`, the tunnel has a new address, and the GPU laptop is still
pointed at the old one. You don't need to reinstall. Create a new setup link (step 2) and run it on
the GPU laptop again. The setup sees that the laptop is already enrolled. It only updates the
address, which takes seconds instead of minutes, and keeps its identity and bookings.

For a test that runs for days, a fixed address is easier. Two options:
- A named Cloudflare tunnel on your own domain (`docs/DEPLOYMENT.md`, section 2).
- Tailscale on both laptops, which gives each a fixed `100.x.y.z` address. Start the server with
  `start-server.cmd` without the tunnel: run `.venv\Scripts\python server\launch.py`.

## 5b. PCs without administrator rights (university labs)

Tick **I have no administrator rights there** when you make the setup link. The setup then:
- needs no admin rights at all;
- installs into the user's own folder (`%LOCALAPPDATA%\CampusGPU`), with Python installed for the
  user only if it is missing;
- runs the agent in the open window. The GPU is shared while that window stays open.

It also puts a **Share my GPU (CampusGPU)** shortcut on the desktop for next time. When the user
logs off, the PC goes offline like any other failure, and the sessions on it end with a refund. To
remove it, close the window, delete the shortcut, and delete `%LOCALAPPDATA%\CampusGPU` and
`%LOCALAPPDATA%\CampusGPU-jobs`.

## 6. Troubleshooting

| Symptom | What to do |
|---|---|
| Setup says *cannot reach* the server | Is `start-server.cmd` still running on this laptop? Open the same address in the GPU laptop's browser |
| The page says the address *only works on this computer* | You opened the portal as `localhost`. Use the `https://...trycloudflare.com` link printed by `start-server.cmd` |
| *The agent did not connect within a minute* | The setup prints the end of the log. Full log: `C:\ProgramData\CampusGPU\agent.log` |
| `nvidia-smi` not found | Install or update the NVIDIA driver, then run the setup link again |
| PyTorch says CUDA not available | Update the NVIDIA driver (version 531 or newer), then run the setup again. Only the missing parts are reinstalled |
| *That test key is not correct* | Copy the key again from the server window. After 8 wrong tries, wait a minute |
| Remove everything from the GPU laptop | PowerShell as admin: `powershell -ExecutionPolicy Bypass -File "$env:TEMP\campusgpu-join\agent\uninstall_agent.ps1"` |

## What is verified and what is not

**Verified on one laptop.** The same steps were rehearsed against a local server:
1. The admin creates a setup link.
2. The installer is downloaded from the server and enrols the PC. This run used a simulated GPU
   and no background service.
3. The page shows *joined*, with the GPU listed.
4. A tester with any email signs in using the key. Someone without the key cannot sign in, even
   when asking for the admin role.
5. *Open JupyterLab* starts a real JupyterLab, which loads through the server's tunnel. Strangers
   are refused.
6. *Release* ends the session and refunds the unused time.

Automated tests cover the join scripts, including that they parse as valid PowerShell, the test
key and its throttling, and the setup-link status.

**Not verified yet**, because it needs the two real laptops:
- the Cloudflare tunnel itself
- the administrator part of the setup (non-admin account, scheduled task, power settings)
- the winget Python install
- PyTorch with the A1000
