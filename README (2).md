# Past The Eye Test NHL bot

Posts to X from GitHub Actions. Nothing runs on your computer.

## What it posts

| When | Post |
|---|---|
| Within about a minute of a game's card on pasttheeyetest.com going final | One post per team: game summary plus that team's game card image |
| Mondays from 10am ET | Weekly GAR leaders for the past Mon–Sun: skaters, then a reply with goalies |
| The 1st of each month from 10am ET | Monthly GAR leaders, same format |

All numbers come from your site's own files (`/nhl/game_cards/index.json` and `/nhl/game_cards/YYYY-MM-DD.json`). If you move those files, update `SITE_DATA` at the top of bot.py. The images come from your game card page's own "Save as PNG" button, which the bot clicks in a headless Chrome. Every post is recorded in `state.json`, so nothing posts twice. The first live run only posts games from that day on, so going live doesn't post a backlog.

## Files

- `bot.py`: the bot (the post wording is in `team_summary`)
- `requirements.txt`: the Python package it needs
- `state.json`: what has been posted (the bot updates this itself)
- `.github/workflows/bot.yml`: the schedule
- `.gitignore`: keeps preview images out of the repo

## Secrets (Settings > Secrets and variables > Actions > Secrets)

`X_CLIENT_ID`, `X_CLIENT_SECRET`, `X_REFRESH_TOKEN`, `GH_PAT`

## Testing and going live

1. Go to **Actions > NHL bot > Run workflow**. Leave "Preview only" checked, type a past date such as `2026-12-05` (and a team like `WSH` to keep it quick), and run it. Open the run to see the posts it *would* make. The images are under **Artifacts → game-card-images** at the bottom of the run's summary page.
2. To post a real test, run it again with a date and "Preview only" unchecked. This uses credits.
3. To turn on the schedule, open **Settings > Secrets and variables > Actions > Variables**, click **New repository variable**, and add `DRY_RUN` with the value `false`. Until you do this, scheduled runs only preview.

## How the timing works

Every day at 11:50am ET, GitHub starts a **watch** run (with a backup start at 5:50pm). It checks the site every minute and posts each team as soon as its card is final. GitHub stops any run after 6 hours, so before that a watch run starts its own replacement. Once every game that night is final and posted, it stops until the next day. The public repo makes these long runs free.

To start watching right away (for example tonight, the first time), go to **Actions > NHL bot > Run workflow**, pick `watch`, and uncheck "Preview only".

To pause the bot, go to **Actions > NHL bot > ⋯ > Disable workflow**. That also stops a watch run from starting its replacement.

## If something breaks

- A failed run sends GitHub's failure email. Open the run to read the error.
- "X sign-in refresh failed" or "Couldn't save the new X refresh token": run the Colab notebook again and paste the new token into `X_REFRESH_TOKEN`. Check that `GH_PAT` hasn't expired.
- "X rejected the post (402/403)": you're probably out of credits, or the app lost Read and Write permission.

## Settings you can change (top of bot.py)

`CARD_THEME` (light or dark image), `TOP_SKATERS`, `TOP_GOALIES`, `LEADERBOARD_HOUR_ET`, `GAME_TYPES` (add `1` to include preseason).
