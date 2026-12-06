# TraceXData Free Lookup Bot

## Features
- 🔒 Force-join 4 channels before use
- 🎁 3 free lookups per user
- 👥 +1 lookup per new referral (old users never count)
- 📱 Smart phone parsing (accepts +91, spaces, dashes, leading 0)
- 📋 JSON response shown with Telegram copy button
- 🌐 Website link on every message
- ⚡ Fast: async I/O + membership cache (5 min TTL)

## Setup (Render)

1. **Create the bot** via [@BotFather](https://t.me/BotFather) → `/newbot` → get `BOT_TOKEN`.

2. **Add the bot as a member/admin** to all 4 channels:
   - https://t.me/Gaurav_beni_0001
   - https://t.me/beniwalmods
   - https://t.me/gauravbeniwalhacker
   - https://t.me/BeniwalzonYT

   > ⚠️ Required — the bot needs to be a member (ideally admin) of each channel so `getChatMember` works for force-join checks.

3. **Push code to GitHub**, then on **Render**:
   - New → **Web Service**
   - Connect repo
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `python bot.py`
   - Add environment variable: `BOT_TOKEN = <your-token>`
   - (Optional) Add **UptimeRobot** pinging `https://<your-service>.onrender.com/health` every 5 min to prevent sleep.

4. **Important**: Render's filesystem is ephemeral. `tracexdata.db` (SQLite) is wiped on each redeploy/restart. That's intentional per your spec ("temporary database").

## How referral works
- User A shares `https://t.me/<bot>?start=<A.user_id>`
- New user B starts via that link → A gets +1 credit.
- If B is already in the DB (old user), **no credit** is added.

## How lookups work
- `lookups_used < 3` → free.
- Else if `credits > 0` → consume 1 credit.
- Else → blocked + shown referral prompt.
