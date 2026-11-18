# CampusGPU: moving to another laptop (for the viva)

Everything you need to present from a different laptop. Read it top to bottom once.

## 0. What you must carry (these are NOT in git)

| Item | Why | Where it is now |
|---|---|---|
| `campusgpu-key.pem` | SSH key for the Azure VM (only needed to redeploy or fix the server) | project root of the old laptop. It is gitignored on purpose. Copy it by USB or your own cloud drive. Never commit it. |
| Admin login for the live site | To approve people and show the admin pages | the admin account you already use |
| The GPU laptop (RTX A1000) | The only real GPU | stays as it is; it needs the agent update (section 4) |

The code itself comes from GitHub: `https://github.com/AhmedRaza-2/campusgpu` (private, branch `phase-12-university` unless merged into `main`).

## 1. Install on the new laptop

1. **Git**, **Python 3.10 to 3.12**, **Node.js 18+** (only if you want to rebuild the website).
2. Clone and enter the project:
   ```
   git clone https://github.com/AhmedRaza-2/campusgpu.git
   cd campusgpu
   git checkout phase-12-university
   ```
3. Python environment and libraries:
   ```
   python -m venv .venv
   .venv\Scripts\python -m pip install -r server\requirements.txt -r requirements-dev.txt
   ```
4. Website build (only needed for a local server):
   ```
   cd web
   npm install
   npm run build
   cd ..
   ```

## 2. The live site (use this for the viva)

**https://campusgpu-ahmed1110.centralindia.cloudapp.azure.com**

It runs on the Azure VM, not on your laptop, so changing laptops does not affect it. Open it from any browser. Log in as admin.

Before the viva, on the live site:
1. Open **Admin > Departments**: create CS and EE, make one person a manager.
2. Open **Admin > GPU prices**: set a price for each GPU model.
3. Open **Share a GPU** on the GPU laptop's account and check it says **Online**.

## 3. If the internet or the live site fails: local demo

```
.venv\Scripts\python scripts\demo.py --fresh --seed
```
This starts a local server with fake GPUs, real agent processes, sample departments, credit requests and prices. Open the address it prints. Everything in the demo order works with it.

Or run just the server: double-click `start-server.cmd` (it makes a public tunnel link).

## 4. The GPU laptop (real GPU)

1. Open the live site on the GPU laptop, go to **Share a GPU**. If it says **Update available**, run the update command shown there. This installs the version that sends checkpoints.
2. The agent re-enrols by itself if it has a stale identity (the "Unknown node token" problem).
3. Check that the PC shows **Online** on the **GPU pool** page. Keep it plugged in and awake.
4. The installer downloads Python libraries (small) and PyTorch plus JupyterLab (several GB, only the first time). Do this the evening before, not in the room.

## 5. How it works (the 30-second version)

- **Server** (Azure VM) = the manager. It keeps the database, decides who gets which GPU, and moves credits. It never runs your code.
- **Agent** (on each GPU PC) = the worker. Every 5 s it asks the server "any work for me?", runs the job on its own GPU, and sends back logs and results.
- **Website** = what students click.
- Star network, **not** peer to peer: PCs never connect to each other, and agents only connect outwards, so firewalls need no setup.

**Running a notebook on the remote GPU:** you click *Open JupyterLab* on the website. The agent on the booked PC starts Jupyter. Your browser talks to the server, the server passes each request through the agent's open outgoing WebSocket to Jupyter, and the answer comes back the same way. The code runs on the PC's GPU. Your laptop only shows the page. To run a normal script, use **Book**, upload the `.py`, watch the live output, and download the results zip.

**Not VS Code:** you do not control the remote PC from VS Code. You write in the browser's JupyterLab (or upload a script). If you want VS Code, write the script locally, then upload it on the Book page.

## 6. Where data lives

| What | Where |
|---|---|
| Users, GPUs, bookings, credits, audit | Database: SQLite file in the server data folder (a Docker volume on the VM) |
| Scripts, logs, result zips | Files in the same data folder |
| Checkpoints | Zip files `checkpoints/<booking-id>.zip` in that folder (not in the database), deleted after 2 days |

## 7. Redeploy or fix the server (only if you changed code)

From the project root, with `campusgpu-key.pem` in place:
```
deploy\deploy.cmd azureuser@campusgpu-ahmed1110.centralindia.cloudapp.azure.com -Domain campusgpu-ahmed1110.centralindia.cloudapp.azure.com -KeyFile .\campusgpu-key.pem
```
Leave out `-AdminEmail`: the server's `.env` already holds it.

If Windows says the key has "bad permissions":
```
icacls campusgpu-key.pem /inheritance:r /grant:r "%USERNAME%:R"
```

## 8. Presenting

1. Open `docs/one-pager/CampusGPU-story.html` in Chrome. Keep the `fonts` folder next to it. Press any key: full screen. `P` pauses, the arrow keys change scene, `Esc` leaves full screen.
2. Show `docs/one-pager/CampusGPU-one-pager.pdf` on the projector if asked for the summary.
3. Read `docs/VIVA_CHEAT_SHEET.md` the evening before: concepts, where in the code, likely questions.
4. Demo order (3 minutes):
   1. Story, then the landing page: request access, admin approves.
   2. Book a script on a GPU and watch the live output.
   3. Split a job into 3 parts and open the merged results.
   4. Close the agent mid-job: the job continues on another PC.
   5. Credits: a student asks, a manager approves, run the credit check.

## 9. Tests (to show proof)

```
.venv\Scripts\python -m pytest server\tests -q
.venv\Scripts\python -m pytest tests_e2e -q
```
171 server tests and 14 end-to-end tests with real agents. Run them once on the new laptop the day before so you know it works there.

## 10. Day-before checklist

- [ ] Code cloned, tests pass on the new laptop
- [ ] `campusgpu-key.pem` copied (only if you need to redeploy)
- [ ] Live site opens and the admin can log in
- [ ] Departments and GPU prices are set on the live site
- [ ] GPU laptop is Online and updated
- [ ] Story HTML opens full screen on the projector (test the real projector if you can)
- [ ] Fallback: `scripts\demo.py --fresh --seed` runs offline
- [ ] Phone hotspot ready in case the room Wi-Fi blocks the site
