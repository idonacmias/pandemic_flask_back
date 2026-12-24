# Putting the game online (Render, free)

One free Render web service runs everything: the `Dockerfile` builds the
frontend (fetched from its own repository) and serves it at `/`, with this
server at `/api`. Three free accounts are needed:

| Service | What for | Why not something else |
|---|---|---|
| [Render](https://render.com) | runs the game | |
| [Neon](https://neon.tech) | the database (PostgreSQL) | Render's free service loses its files when it sleeps, and Render's free database is deleted after 30 days |
| [Brevo](https://www.brevo.com) | sends the emails (password reset) | Render's free plan blocks the mail ports Gmail needs |

Keys and passwords go only into Render's settings (step 4), never into the code.

## 1. GitHub: the code Render builds

Render builds from GitHub, so push both repositories. The Dockerfile takes the
frontend from its `master` branch: merge the frontend's work into `master`, or
change `ARG FRONT_REF=master` in the Dockerfile to the branch to use.

## 2. Neon: the database

1. Sign up (GitHub or Google login works) and create a project. Pick the region
   nearest to your players, e.g. *Europe (Frankfurt)*.
2. On the project's dashboard press **Connect**. Turn **Connection pooling off**
   (the game is one server with a few connections; the direct address is simplest).
3. Copy the connection string: `postgresql://user:password@...neon.tech/neondb?sslmode=require`.
   It holds the database password: paste it only into Render (step 4).

The game creates its tables by itself on its first start.

## 3. Brevo: the emails

1. Sign up for the free plan (300 emails a day).
2. **Senders, Domains & Dedicated IPs → Senders → Add a sender**: name
   "Pandemic Game", the game's Gmail address. Brevo emails it a code: confirm it.
3. **SMTP & API → API Keys → Generate a new API key**. Copy it (shown once).

Emails sent from a Gmail address through another service may land in spam at
first; marking one "Not spam" helps. A domain of your own fixes it for good
(later).

## 4. Render: the game

1. Sign up with GitHub and allow Render to see the `pandemic_flask_back` repository.
2. **New → Blueprint**, pick `pandemic_flask_back` and the branch to run. Render
   reads `render.yaml` and asks for the four settings:
   - `DATABASE_URL`: Neon's connection string (step 2)
   - `BREVO_API_KEY`: Brevo's key (step 3)
   - `MAIL_FROM`: the sender address confirmed in Brevo
   - `ERROR_EMAIL`: your own address, where the server's errors are emailed
3. Create it. The first build takes a few minutes. The game is then at
   `https://pandemic-game.onrender.com` (or a similar name: Render shows it).
   Pick the same region as Neon if Render asks.

Check it: open the address, create an account with your email, and open the
confirmation link that arrives. In Render's **Logs**, each email shows as
`[mail] sent ...`.

### Log in with Google (optional)

In Google Cloud Console, add `https://<the game's address>/api/auth/google/callback`
to the OAuth client's **Authorized redirect URIs** (README.md, "Log in with
Google"). In Render → the service → **Environment**, add `GOOGLE_CLIENT_ID`
and `GOOGLE_CLIENT_SECRET`; it redeploys by itself. To let everyone log in
with Google, not only the test users: **Publish app** on the consent screen.

## Good to know

- **Sleeping.** After 15 minutes without visitors the free service sleeps; the
  next visit waits about a minute while it wakes. Nothing is lost: games are
  rebuilt from the database.
- **Updates.** A push to the backend's branch deploys by itself. After a
  frontend change: Render → the service → **Manual Deploy → Clear build cache &
  deploy** (otherwise Docker reuses the frontend it fetched before).
- **Your current games** stay in your local database (`back/instance/pandemic.db`);
  the online game starts empty.
- **Locally nothing changes**: `back/.env` with Gmail keeps working there.
- Try the production setup locally: `cd front && npm run e2e:prod` runs the
  browser tests on one gunicorn server serving the pages and `/api`.
