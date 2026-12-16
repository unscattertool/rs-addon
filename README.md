# Retail Sales by Unscatter

A small, password-protected, read-only website at **https://addon.unscatterllc.com/rs**. For each client it
shows the sales and receivables summary that the Unscatter platform publishes: what's left to invoice, unpaid
invoices by age, ordered vs invoiced by month, top customers and products, and orders and invoices that don't
match up. Every table has a CSV download.

The platform database stays on Tammy's PC. The platform builds the summary and sends it here only when someone
clicks **Publish now** on its Retail Sales screen. This app never connects to Zoho or to the platform.

One installation serves any number of clients. Adding a client means adding a few lines of settings, not code.

---

## Install on Namecheap (cPanel) with Git, about 20 minutes

1. **Subdomain.** In cPanel → Domains, create `addon.unscatterllc.com` if it isn't there yet. Under
   SSL/TLS Status, run **AutoSSL** so it has HTTPS.
2. **Repository.** cPanel → **Git™ Version Control** → Create:
   - Clone a repository: on
   - Clone URL: `https://github.com/unscattertool/rs-addon.git` (public, so no key is needed)
   - Repository path: `repositories/rs-addon`
3. **Deploy.** Open the repository in Git Version Control → **Pull or Deploy** → **Deploy HEAD Commit**.
   `.cpanel.yml` copies the app to `~/pythonapps/rs-addon` (outside public_html). It never touches
   `instance/`, where users, clients and published data live.
4. **Python app.** cPanel → **Setup Python App** → Create Application:
   - Python version: 3.9 or newer
   - Application root: `pythonapps/rs-addon`
   - Application URL: `addon.unscatterllc.com` / `rs`
   - Application startup file: `passenger_wsgi.py`, Entry point: `application`
5. **Packages.** On the same screen, copy the "Enter to the virtual environment" command. Open cPanel
   **Terminal**, paste it, then run:
   ```
   cd ~/pythonapps/rs-addon
   pip install -r requirements.txt
   python manage.py new-secret
   python manage.py new-secret
   ```
   The first value is the session key; the second is CRS's push token.
6. **Environment variables** (Setup Python App → your app → Environment variables):
   | Name | Value |
   |---|---|
   | `RS_SECRET_KEY` | the first `new-secret` value (required, or the app won't start) |
   | `RS_PUSH_TOKEN_CRS` | the second `new-secret` value |
   | `RS_TITLE` | `Retail Sales by Unscatter` (optional) |
   | `RS_BASE_PATH` | `/rs` (the default; change only if the Application URL path changes) |
7. **Clients.** Copy `instance.example/clients.json` to `instance/clients.json`:
   ```json
   {"clients": {"crs": {"name": "CRS", "push_token_env": "RS_PUSH_TOKEN_CRS"}}}
   ```
8. **Your login.**
   ```
   python manage.py add-user tammy@unscatterllc.com --name "Tammy" --admin
   ```
9. **Restart** the app in Setup Python App, then open https://addon.unscatterllc.com/rs and sign in.
10. **Connect the platform.** In the platform: Retail Sales → Sales & Receivables → **Publish online**.
    App address `https://addon.unscatterllc.com/rs`, client id `crs`, and the same push token as
    `RS_PUSH_TOKEN_CRS`. Save settings, then **Publish now**. `python manage.py status` on the server shows
    what arrived.

## Updating

Push to the repository, then in cPanel → Git Version Control → **Pull or Deploy**: **Update from Remote**, then
**Deploy HEAD Commit**. The deploy restarts the app. If `requirements.txt` changed, run `pip install -r
requirements.txt` in the app's virtual environment first.

## Day to day

| Task | Command (cPanel Terminal, inside the virtual environment, in `~/pythonapps/rs-addon`) |
|---|---|
| Give someone access to one client | `python manage.py add-user name@example.com --name "Name" --clients crs` |
| Reset a password (also signs them out everywhere) | `python manage.py set-password name@example.com` |
| Remove access now | `python manage.py disable-user name@example.com` |
| See who has access | `python manage.py list` |
| See what each client last published | `python manage.py status` |

Changes take effect right away. Sign-ins, failed attempts, publishes and CSV downloads are logged in
`instance/access.log`.

## Add another client

1. `python manage.py new-secret`, and add the value as an environment variable, e.g. `RS_PUSH_TOKEN_ACME`.
2. Add `"acme": {"name": "Acme", "push_token_env": "RS_PUSH_TOKEN_ACME"}` to `instance/clients.json`.
3. Restart the app (so it sees the new variable), then set up **Publish online** for that client in the platform.

## Sign in through the Unscatter dashboard (optional)

The app can accept the same one-time sign-in tickets as Finance from portal.unscatterllc.com. It does this when
`instance/sso.json` exists (see `instance.example/sso.json`), using the ticket audience `rs`. The portal gateway
needs an `rs` entry that sends people to `https://addon.unscatterllc.com/rs/sso`. Until that exists, people
sign in here with the email and password set up with `manage.py`. Users added with `--portal-only` can only
use the dashboard sign-in.

## What the platform sends

`POST /rs/api/<client id>/publish` with `Authorization: Bearer <push token>` and a gzip JSON body of kind
`unscatter-retail-sales`, version 1. It contains totals (`metrics`) and lists: `openOrders`, `aging`, `unpaid`,
`topBalances`, `trend`, `topCustomers`, `topProducts`, `ordersWithoutInvoice` and `invoicesUnlinked`, each
capped at 2,000 rows. The app keeps the latest copy as `instance/rs_<id>.json` and the one before it as
`rs_<id>.prev.json`.

## Security summary
- Passwords are stored only as salted hashes. Sign-ins lock for 15 minutes after 5 failed tries.
- HTTPS only. The session cookie is Secure, HttpOnly, SameSite and limited to `/rs`, so other apps on
  addon.unscatterllc.com never receive it. Sessions end after 8 hours; changing a password ends them sooner.
- Every form is protected against cross-site requests. Strict security headers are set, and search engines are
  asked not to index anything.
- Each user sees only the clients assigned to them. Unassigned clients show "Not found".
- Each client has its own push token, compared in constant time. One client's token can't publish another's data.
- Secrets live in environment variables. Settings, users and published data live in `instance/`, outside the
  web root and outside git.
- Shared hosting is the weak point: anyone with the cPanel login can read the secrets and data. Use a strong
  cPanel password with two-factor authentication.

## Developing locally

```
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt pytest
python -m pytest
set RS_SECRET_KEY=any-32-or-more-characters-for-local-use-only
set RS_INSECURE_DEV=1
set RS_BASE_PATH=/
flask --app passenger_wsgi:application run
```
