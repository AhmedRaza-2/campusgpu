# Putting CampusGPU on the internet (a permanent website)

The website (portal, scheduler, database) runs on one small Linux server in the cloud, with a fixed
`https://` address that never changes and stays up 24/7. GPU computers and users only visit the
website: GPU owners run a setup file once, users book GPUs in the browser.

```
laptops and lab PCs with GPUs ──outbound HTTPS──►  https://campusgpu-xyz.eastus.cloudapp.azure.com  ◄── users' browsers
        (agents)                                    cloud server: Caddy (HTTPS) ─► CampusGPU (Docker)
```

The server needs no GPU and very little power: 1 CPU and 1 GB of memory is enough.

## 1. Get a free server

Any Ubuntu 22.04/24.04 server works (Azure, Oracle Cloud Free Tier, DigitalOcean, a university VM).
These steps use **Azure for Students**: 100 USD of credit, no credit card, sign in with the university
email. The smallest server costs about 8 USD a month, so the credit lasts well past the semester.

1. Open <https://azure.microsoft.com/free/students> and activate it with your university email.
2. In the Azure portal: **Create a resource > Virtual machine**.
   - Image: **Ubuntu Server 24.04 LTS**. Size: **B1s** (or B2s for faster updates).
   - Authentication: **SSH public key**. Azure lets you download the key file (`.pem`) at the end.
     A password also works.
   - Inbound ports: allow **SSH (22), HTTP (80), HTTPS (443)**.
   - Create, and download the key when asked.
3. Open the new VM > **Overview > Public IP address** (click it) > **Configuration**:
   - DNS name label: for example `campusgpu-ahmed`. Save.
   - The VM now has a fixed name such as `campusgpu-ahmed.eastus.cloudapp.azure.com`. Use this name,
     not the IP address: it also works with Google sign-in later.
4. If you downloaded a key file, make it private, or Windows' `ssh` refuses to use it. In a Command
   Prompt run:
   `icacls C:\path\to\key.pem /inheritance:r /grant:r "%USERNAME%:R"`

## 2. Install CampusGPU on it (one command)

On your Windows laptop, in the project folder:

```bat
deploy\deploy.cmd azureuser@campusgpu-ahmed.eastus.cloudapp.azure.com -Domain campusgpu-ahmed.eastus.cloudapp.azure.com -AdminEmail you@gmail.com -KeyFile C:\path\to\key.pem
```

The command does four things:
1. Packs the project.
2. Copies it to the server over SSH. The repository stays private, and the server never needs
   GitHub.
3. Installs Docker.
4. Builds and starts CampusGPU behind Caddy, which gets a free HTTPS certificate by itself.

The first run takes 5 to 10 minutes. It ends with:

```
  Website      : https://campusgpu-ahmed.eastus.cloudapp.azure.com
  Admins       : you@gmail.com
```

Without `-Domain` it uses a free name made from the IP address, for example
`20-30-40-50.sslip.io`.

## 3. First steps on the website

1. Open the website, press **Request access** and use the admin email. Addresses on the admin
   list are let in at once: you are the lab admin.
2. Share the website link. Nobody can sign themselves up: each person presses **Request access**
   (name, email, password, department, what it is for) and waits. You approve or decline them under
   **Admin > People > Waiting for approval**; approved people get the welcome credits and sign in
   with their email and password. A forgotten password: Admin > People > **Reset password**, then
   the person sends a new request, which you approve again.
3. Share GPUs: on each computer with a GPU, open the website and go to **Share a GPU** >
   **Make setup link**. Then run the downloaded file on that computer. For lab PCs, a lab admin
   uses Admin > Lab PCs.
4. Use GPUs: on **GPU pool**, click **Open JupyterLab**, or go to **Book** to upload a script.
   You can run it once, try several settings at once, or split the work across several GPUs.

## 4. Updating

Run the same `deploy\deploy.cmd ...` command again after changing the code. The database, results,
certificates and secrets are kept. Computers that share a GPU then show **Update available** on
*Share a GPU* and in Admin > Lab PCs, with a one-line update. They keep their name, settings and
earnings.

## 5. Settings

Settings live in `/opt/campusgpu/deploy/.env` on the server. After changing it, run
`cd /opt/campusgpu/deploy && sudo docker compose up -d`.

| Setting | Meaning |
|---|---|
| `CGPU_INVITE_KEY` | Needed once to create an account. Change it to stop new sign-ups with old links |
| `CGPU_ADMIN_EMAILS` | Comma-separated admins |
| `CGPU_UNI_EMAIL_RULES` | `*` = everyone counts as a member. Later e.g. `@uni.edu.pk` (see `docs/DEPLOYMENT.md`) |
| `CGPU_GOOGLE_CLIENT_ID` / `CGPU_GOOGLE_CLIENT_SECRET` | Optional Google sign-in. Redirect URI: `https://<your domain>/api/auth/google/callback` |

## 6. Looking after it

| Task | Command (on the server) |
|---|---|
| Logs | `cd /opt/campusgpu/deploy && sudo docker compose logs --tail 100 app` |
| Restart | `cd /opt/campusgpu/deploy && sudo docker compose restart` |
| Backup of all data | `sudo docker run --rm -v campusgpu_cgpu-data:/data -v $PWD:/b alpine tar czf /b/campusgpu-backup.tgz -C / data` |
| Stop paying while not needed | Azure portal > VM > **Stop**. The DNS name stays the same; start it again later |

## 7. If something does not work

| Symptom | What to do |
|---|---|
| `deploy.cmd` says *Permission denied (publickey)* | Wrong user name (Azure's default is `azureuser`) or key file. Try `ssh -i key.pem azureuser@<address>` |
| *UNPROTECTED PRIVATE KEY FILE* | Run the `icacls` command from step 1.4 |
| The website does not open after setup | Ports 80 and 443 must be allowed in Azure: VM > Networking > Add inbound port rule |
| *did not answer yet* at the end | The HTTPS certificate can take a minute. Open the address again; see the logs of `caddy` |
| Build stops with *Killed* | Out of memory on a 1 GB server: the setup adds swap, run it again. Or choose size B2s |
