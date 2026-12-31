# GitHub App Setup: Private Repositories and Webhooks

ChangeMind can analyze public repositories with no setup at all. To analyze
**private** repositories — and to react automatically to pushes and pull
requests through **webhooks** — you connect a GitHub App that you own. A
GitHub App is like a limited, revocable key: you choose exactly which
repositories it can see, it gets read-only access, and you can uninstall it
at any time.

This guide takes about 10 minutes. You will:

1. Create the GitHub App on GitHub.
2. Install it on the private repositories you want to analyze.
3. Download its private key and give ChangeMind four settings.
4. Restart ChangeMind and connect a private repository.

> **Keep two things secret:** the private key file (`.pem`) and the webhook
> secret. Never commit them to a repository, paste them into a chat, or
> share them with anyone. They live only on the machine running ChangeMind.

---

## Step 1: Create the GitHub App

1. Open <https://github.com/settings/apps/new> (sign in first if asked).
   For an organization, use
   `https://github.com/organizations/YOUR-ORG/settings/apps/new` instead.
2. **GitHub App name:** something like `ChangeMind AI`. Names must be unique
   across all of GitHub, so if it is taken, add your username, for example
   `ChangeMind AI (your-username)`.
3. **Homepage URL:** any page you control — your ChangeMind repository URL
   works well.
4. Leave **Callback URL**, **Setup URL**, and the OAuth / device-flow
   options blank or unchecked. ChangeMind does not use them.

### Webhook settings

5. Keep **Active** checked under **Webhook**.
6. **Webhook URL:** the public HTTPS address of your ChangeMind server plus
   `/api/github/webhook`, for example:

   ```text
   https://your-server.example.com/api/github/webhook
   ```

   GitHub must be able to reach this address from the internet, so
   `http://localhost:8000/...` will **not** work. If ChangeMind runs on
   your own computer, use a tunnel for testing (see
   [Local development with a tunnel](#local-development-with-a-tunnel)).
   You can also create the app now with a placeholder HTTPS URL and correct
   it later under the app's **General** settings — private-repository
   analysis works without webhooks.
7. **Webhook secret:** generate a long random value and paste it here. Keep
   a copy; ChangeMind needs the exact same value in Step 4. With Python
   installed, run:

   ```bash
   python -c "import secrets; print(secrets.token_hex(32))"
   ```

   Treat the result like a password. Do not reuse a password you use
   anywhere else.
8. Keep **SSL verification** enabled.

### Permissions

Under **Repository permissions**, set only these:

| Permission | Access | Why |
| --- | --- | --- |
| **Contents** | Read-only | Clone and read the repository code for analysis. |
| **Metadata** | Read-only | Basic repository information (GitHub selects this automatically). |
| **Pull requests** | Read and write | **Only** if you want ChangeMind to post analysis comments on pull requests. Leave it at *No access* otherwise. |

Leave every other permission at **No access**. ChangeMind never writes to
your code and never executes it.

### Events

Under **Subscribe to events**, check:

- **Push** — analyze new commits automatically.
- **Pull request** — analyze pull requests when they are opened or updated.

### Who can install it

9. Under **Where can this GitHub App be installed?** choose
   **Only on this account** (recommended). This keeps the app private to
   you or your organization.
10. Click **Create GitHub App**.

You land on the app's settings page. Note the **App ID** shown near the top
of the **General** tab — you need it in Step 4.

### Download the private key

11. On the same **General** tab, scroll to **Private keys** and click
    **Generate a private key**. A `.pem` file downloads.
12. Move it **outside** every git repository folder, for example to
    `C:\Users\you\.changemind\changemind-app.pem` on Windows or
    `~/.changemind/changemind-app.pem` on Linux/macOS.

The key is shown only once at download time. If you lose it, generate a new
one on this page and delete the old one — no problem. ChangeMind expects
the unencrypted `.pem` exactly as GitHub provides it; do not add a
passphrase to it.

---

## Step 2: Install the app on your repositories

Creating the app is not enough — you also install it where it may read:

1. In the app's settings, click **Install App** in the left sidebar.
2. Click **Install** next to your account (or organization).
3. Choose **Only select repositories** and pick the private repositories
   ChangeMind may analyze. (You can change this list later under
   **Settings → Applications → Installed GitHub Apps → Configure**.)
4. Click **Install**.

If you later add a repository, edit the installation and add it there;
ChangeMind picks it up automatically.

---

## Step 3: (Optional) Find the installation ID

ChangeMind normally discovers the installation for each repository by
itself, so this step is optional. If you want to pin one installation, open
<https://github.com/settings/installations>, click **Configure** next to
your app, and copy the number at the end of the URL
(`.../settings/installations/12345678` → the ID is `12345678`).

---

## Step 4: Give ChangeMind the settings

ChangeMind reads these environment variables when the server starts:

| Variable | Required | Value |
| --- | --- | --- |
| `GITHUB_APP_ID` | Yes | The numeric **App ID** from Step 1. |
| `GITHUB_APP_PRIVATE_KEY_PATH` | Yes | Full path to the downloaded `.pem` file. |
| `GITHUB_WEBHOOK_SECRET` | For webhooks | The exact secret you pasted into GitHub in Step 1. |
| `GITHUB_APP_INSTALLATION_ID` | No | Installation ID from Step 3; leave unset to auto-discover per repository. |
| `CHANGEMIND_PR_COMMENTS` | No | `1` to let ChangeMind post analysis comments on pull requests (also needs the Pull requests permission). Default: off. |

Set them in the same terminal you start the server from, then restart
ChangeMind (stop it with `Ctrl+C` first if it is running).

**Windows (PowerShell),** from the ChangeMind folder:

```powershell
$env:GITHUB_APP_ID = "123456"
$env:GITHUB_APP_PRIVATE_KEY_PATH = "C:\Users\you\.changemind\changemind-app.pem"
$env:GITHUB_WEBHOOK_SECRET = "paste-the-secret-here"
# Optional:
# $env:GITHUB_APP_INSTALLATION_ID = "12345678"
# $env:CHANGEMIND_PR_COMMENTS = "1"
.\run.ps1
```

**Linux / macOS,** from the ChangeMind folder:

```bash
export GITHUB_APP_ID="123456"
export GITHUB_APP_PRIVATE_KEY_PATH="$HOME/.changemind/changemind-app.pem"
export GITHUB_WEBHOOK_SECRET="paste-the-secret-here"
# Optional:
# export GITHUB_APP_INSTALLATION_ID="12345678"
# export CHANGEMIND_PR_COMMENTS="1"
./run.sh
```

These settings last only for that terminal window. For a permanent setup,
set them in your hosting provider's environment settings, or in Windows
through **Settings → System → About → Advanced system settings →
Environment variables**, then open a fresh terminal.

---

## Step 5: Connect a private repository

1. Open the dashboard at <http://127.0.0.1:8000/>.
2. Connect the private repository exactly like a public one, using its
   normal URL, for example `https://github.com/your-username/your-private-repo`.
3. ChangeMind exchanges the app credentials for a short-lived access token
   (valid about one hour, kept in memory only) and clones the repository
   read-only.

If this works, private-repository access is fully set up. Webhooks are the
remaining piece.

---

## Step 6: Test the webhook

1. In the app's settings on GitHub, open the **Advanced** tab. Under
   **Recent deliveries** you should see a `ping` delivery from when the
   webhook was created or last saved.
2. Click it, then **Redeliver**. A successful delivery shows a `200`
   response. (If your server was not reachable when the app was created,
   the first ping may show as failed — redelivering after the server is up
   is the fix.)
3. For a real test, push a small commit to an installed repository, or
   open a pull request. A `push` or `pull_request` delivery should appear
   in **Recent deliveries**, and the new analysis should show up in
   ChangeMind's history.

---

## Local development with a tunnel

GitHub cannot deliver webhooks to `localhost`. For testing on your own
computer, expose the local server through a tunnel and use the tunnel's
HTTPS address as the webhook URL:

```bash
# Cloudflare Tunnel (no account needed for a quick tunnel)
cloudflared tunnel --url http://localhost:8000

# or ngrok
ngrok http 8000
```

The tool prints a public address such as
`https://random-words.trycloudflare.com`. Set the app's **Webhook URL** to
that address plus `/api/github/webhook`.

Important tunnel notes:

- Quick-tunnel addresses change every time you restart the tunnel, so
  update the webhook URL in the app settings each time.
- A tunnel exposes your whole ChangeMind dashboard to the internet, not
  just the webhook endpoint. Use it only while testing, stop it when you
  are done, and never share the tunnel address publicly. The webhook
  secret still protects the webhook endpoint itself: deliveries with a bad
  signature are rejected.
- For everyday use, run ChangeMind on a server with its own HTTPS domain
  instead of a tunnel.

---

## Security notes

- **Never commit** the `.pem` key or the webhook secret to any repository,
  including a private one. Keep the key outside repository folders so it
  cannot be committed by accident. If either ever leaks, generate a new
  private key (and delete the old one) and set a new webhook secret in
  both GitHub and ChangeMind.
- **Least access:** Contents read-only is enough to analyze. Add Pull
  requests read-and-write only if you want PR comments, and install the
  app on selected repositories only.
- **Short-lived tokens:** ChangeMind signs a 10-minute app token to request
  a roughly one-hour installation token. Tokens are cached in memory only
  and are never written to disk or logs.
- **Read-only analysis:** repository code is read and analyzed; it is never
  executed, and suggested test commands are shown for you to run yourself.
- **Revoking access:** uninstalling the app, removing a repository from
  the installation, or deleting the private key immediately cuts off
  ChangeMind's access.

---

## Troubleshooting

| Symptom | Likely cause and fix |
| --- | --- |
| **401 / "GitHub rejected the GitHub App credentials"** | Wrong `GITHUB_APP_ID`, or the `.pem` file does not belong to this app (for example an old key after regenerating). Re-check the App ID on the app's General tab, confirm `GITHUB_APP_PRIVATE_KEY_PATH` points to the key downloaded for this app, and restart the server. Also check the server clock — tokens are time-sensitive. |
| **404 / "Repository not found, or the GitHub App does not have access"** | The app is not installed on that repository, or the repository was not selected in the installation. Open **Settings → Applications → Installed GitHub Apps → Configure** and add the repository. A typo in the owner/repository URL gives the same message (GitHub hides private repositories you cannot access). |
| **Webhook signature mismatch / deliveries rejected** | `GITHUB_WEBHOOK_SECRET` on the server differs from the secret in the app settings — often an extra space or an old value after editing. Paste the same value in both places and restart ChangeMind. |
| **Webhook not received at all** | The webhook URL is not reachable from the internet: it points to `localhost`, the tunnel is stopped, or the tunnel address changed. Check **Recent deliveries** on the app's Advanced tab for the error, fix the URL, then **Redeliver**. Also confirm **Active** is checked and the Push / Pull request events are subscribed. |
| **"Private key is encrypted" error** | The `.pem` file was re-encrypted with a passphrase. ChangeMind uses the unencrypted key exactly as GitHub downloads it; generate a fresh key and protect the file with filesystem permissions instead. |
| **Private repo works, but no PR comments appear** | PR comments need all three: Pull requests permission set to *Read and write*, `CHANGEMIND_PR_COMMENTS=1`, and the Pull request event subscribed. After changing app permissions, GitHub asks the installation owner to approve the change — accept it under **Settings → Applications**. |
| **Nothing changed after editing settings** | Environment variables are read at startup. Stop the server (`Ctrl+C`), set the variables in the same terminal, and start it again. Variables set in a different terminal window do not apply. |
