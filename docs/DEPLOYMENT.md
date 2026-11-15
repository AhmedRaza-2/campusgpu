# Deploying CampusGPU

There is no central server yet, so the server runs on **any always-on Windows PC** (a spare PC, a
lab PC, later a VM). Lab PCs only need outbound internet access to that PC.

```
students / faculty --HTTP(S)--> server PC :8000  <--outbound HTTPS + WebSocket-- lab PCs (agents)
```

## 1. The server PC

1. Install **Python 3.11+** (python.org, tick "Add to PATH") and, only to build the portal,
   **Node.js 18+**.
2. Copy this repository to the PC, for example `C:\CampusGPU`.
3. In PowerShell:

   ```powershell
   cd C:\CampusGPU
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r server\requirements.txt
   cd web; npm install; npm run build; cd ..      # or copy a built web\dist folder
   copy server\.env.example server\.env
   notepad server\.env                            # see "Settings" below
   cd server; python run.py                       # http://<this-pc>:8000
   ```

4. Allow other PCs to reach it (run as administrator, once):

   ```powershell
   New-NetFirewallRule -DisplayName "CampusGPU server" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow
   ```

5. Start it automatically after a reboot (as administrator):

   ```powershell
   $py = "C:\CampusGPU\.venv\Scripts\python.exe"
   $action = New-ScheduledTaskAction -Execute $py -Argument "run.py --port 8000" -WorkingDirectory "C:\CampusGPU\server"
   $settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit 0
   Register-ScheduledTask -TaskName "CampusGPU Server" -Action $action -Trigger (New-ScheduledTaskTrigger -AtStartup) `
       -Settings $settings -User "SYSTEM" -RunLevel Highest
   ```

6. Sign in with an address listed in `CGPU_ADMIN_EMAILS`. That account is an admin.

### Settings (`server/.env`)

The important ones (all are documented in `.env.example`):

| Setting | What to put |
|---|---|
| `CGPU_PUBLIC_URL` | The address people type, e.g. `http://10.10.1.5:8000` or `https://gpu.uni.edu.pk` |
| `CGPU_UNI_EMAIL_RULES` | Who counts as university, e.g. `@uni.edu.pk` or `regex:\.pgc@gmail\.com$` |
| `CGPU_FACULTY_EMAIL_RULES` | Which university addresses are faculty (others are students; admins can change roles) |
| `CGPU_ADMIN_EMAILS` | Your lab admins |
| `CGPU_GOOGLE_CLIENT_ID` / `_SECRET` | From Google Cloud (next section) |
| `CGPU_DEV_LOGIN` | `true` only for demos. Must be `false` in production |

Prices, booking limits and the queue policy are changed in the portal under **Admin > Settings**.

## 2. Reaching the server from outside the campus

The lab PCs never need inbound connections; only the server must be reachable. Options:

- **Campus only**: use `http://<server-ip>:8000`. Nothing else to do.
- **Cloudflare Tunnel** (free, no router or firewall changes): install `cloudflared` on the server PC.
  For a quick demo run `cloudflared tunnel --url http://localhost:8000`; it prints a random
  `https://….trycloudflare.com` address that changes each time. For a permanent address create a
  named tunnel on a domain you control (Cloudflare docs: "Create a locally-managed tunnel").
- **University IT**: ask for a sub-domain (for example `gpu.uni.edu.pk`) that forwards to the
  server PC with HTTPS. This is the cleanest long-term option.

With HTTPS in front, set `CGPU_PUBLIC_URL=https://…` and `CGPU_COOKIE_SECURE=true`. Lab PC agents
can use the same public address, so lab PCs in other buildings work too.

## 3. Google sign-in (university accounts)

Google only accepts sign-in redirects to **`http://localhost`** or an **HTTPS address with a real
domain**, not to a bare IP like `http://10.10.1.5`. So for Google sign-in you need one of the
options from section 2 (or test on the server PC itself via `http://localhost:8000`).

1. Go to https://console.cloud.google.com, create a project ("CampusGPU").
2. **OAuth consent screen**: if your university accounts are Google Workspace accounts, choose
   **Internal** (only your university can sign in). Otherwise choose **External** and add your
   test users while the app is in testing mode. Scopes: `openid`, `email`, `profile`.
3. **Credentials > Create credentials > OAuth client ID > Web application**. Add the authorised
   redirect URI `<CGPU_PUBLIC_URL>/api/auth/google/callback`, for example
   `https://gpu.uni.edu.pk/api/auth/google/callback` (and `http://localhost:8000/api/auth/google/callback`
   for testing on the server PC).
4. Put the client ID and secret into `server/.env`, set `CGPU_UNI_EMAIL_RULES`, restart the server.
   The sign-in page now shows *Continue with your university Google account*.

Only verified Google emails are accepted. Addresses that match no university rule are refused
unless `CGPU_ALLOW_EXTERNAL=true` (then an admin approves each outsider).

## 4. Lab PCs

**Simplest:** in the portal go to **Admin > Lab PCs > Add a lab PC**, then open the setup link on
the lab PC (or paste the one-line command). It downloads the agent from the server and runs the
installer below, including Python, and PyTorch + JupyterLab if you ticked the box. The manual
steps that follow are for when you prefer to prepare things yourself.

Per lab PC (Windows 10/11 with an NVIDIA GPU):

1. Install the latest **NVIDIA driver**. Check with `nvidia-smi` in a terminal.
2. Install **Python 3.11+** "for all users".
3. Prepare the Python that jobs will use, with the ML libraries students need, for example:

   ```powershell
   py -3.11 -m venv C:\CampusGPU-jobs
   C:\CampusGPU-jobs\Scripts\pip install torch torchvision --index-url https://download.pytorch.org/whl/cu121
   C:\CampusGPU-jobs\Scripts\pip install jupyterlab numpy pandas scikit-learn matplotlib
   ```

4. In the portal: **Admin > Lab PCs > Create code** (for example "CS Lab 2").
5. Copy the `agent` folder to the lab PC and run in PowerShell **as administrator**:

   ```powershell
   cd <copied>\agent
   powershell -ExecutionPolicy Bypass -File install_agent.ps1 -Server http://10.10.1.5:8000 -Code <CODE> `
       -Lab "CS Lab 2" -JobsPython C:\CampusGPU-jobs\Scripts\python.exe
   ```

   The installer creates a non-admin account `campusgpu`, installs the agent to
   `C:\Program Files\CampusGPU`, enrols the PC and registers a task that starts at boot and
   restarts on failure. Logs: `C:\ProgramData\CampusGPU\agent.log`.

6. The PC appears under **GPU pool** within seconds.

**Docker (optional, recommended for outside users).** Install Docker Desktop with the WSL 2 backend
and the NVIDIA driver, then add `-Runner docker` to the installer. Jobs then run in containers with
memory, CPU and process limits, and you can tick **Outside users: Allowed** for that PC.

**People who sit at the lab PC.** If somebody uses a GPU locally, the agent reports it as *In use
at the PC* and new jobs avoid it. For lab hours, set the PC to **Maintenance** (running jobs
continue, no new bookings, reservations move elsewhere).

To remove the agent: `powershell -ExecutionPolicy Bypass -File uninstall_agent.ps1`.

## 5. Before going live

- [ ] `CGPU_DEV_LOGIN=false` (`start-server.cmd` is for tests only: it turns on the test sign-in, protected by a key)
- [ ] Google sign-in works and `CGPU_UNI_EMAIL_RULES` matches your university addresses
- [ ] HTTPS in front of the server, `CGPU_COOKIE_SECURE=true`
- [ ] Prices and limits reviewed under Admin > Settings
- [ ] Lab PCs used by outsiders run the Docker runner
- [ ] Nightly copy of `server/data` (database, uploads and results) to another disk
- [ ] More than about 50 lab PCs or heavy use: switch to PostgreSQL (`CGPU_DATABASE_URL`)

## 6. Troubleshooting

| Symptom | Check |
|---|---|
| Lab PC stays offline | On the lab PC: `C:\ProgramData\CampusGPU\agent.log`; can it open `<server>/api/health` in a browser? |
| No GPUs listed | `nvidia-smi` on the lab PC; for testing re-enrol with `-SimulateGpus 2` |
| Job fails at once | The session page shows the output; is the package installed in the jobs Python? |
| JupyterLab never opens | `jupyterlab` must be installed in the jobs Python |
| Google sign-in error | The redirect URI in Google Cloud must equal `CGPU_PUBLIC_URL` + `/api/auth/google/callback` |
