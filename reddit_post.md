# Reddit post — Android Recomp · Steam Cloud Index

## Suggested title

I built a free, auto-updating index of Android ports (recomp/decomp) that support Steam Cloud

## Post body (copy-paste ready)

Hey everyone! I built a small website that indexes Android game ports (recompilations and decompilations from the Recompa and DroidRecomp communities) and highlights which ones actually support **Steam Cloud saves**.

**Link:** https://matteoc-lang.github.io/android-recomp-steam-cloud/
**Source (it's open):** https://github.com/matteoc-lang/android-recomp-steam-cloud

### What it does

- Scans **1,400+ ports** from the public recomp catalogs daily (GitHub Actions cron, auto-updates every day at 04:00 UTC).
- For each port it checks the repo's README/issues/code for **Steam Cloud evidence** (Steamworks, JavaSteam, SteamKit, "steamapps" mentions…) and classifies each game as high or medium confidence.
- Games with multiple ports are **grouped into one card** showing all available variants, so you can pick the best one.
- Each card shows the **evidence snippets** — you can verify the Steam Cloud claim yourself, it's not a black box.

### Current numbers (as of today)

| | |
|---|---|
| Ports scanned | 1,491 |
| Games with Steam Cloud support | **46** (40 high confidence, 6 medium) |
| Games with non-Steam cloud saves (Google Drive, Syncthing…) | 28 |
| Recently added (last 7 days, Steam only) | 5 |

### Notable entries

Terraria (via tML Pocket Launcher), Slay the Spire, Project Zomboid, Hollow Knight (and Silksong), Celeste, Minecraft Bedrock ports, Dark Cloud 2 (non-Steam cloud section)…

### Caveats (being honest)

- It's **evidence-based**, not official: a "high confidence" badge means the repo documents Steam Cloud integration, but I can't test every APK.
- Medium-confidence entries are worth a quick check before relying on them.
- Some ports are archived or WIP — the site flags them.

### A hope for the future

I'd love to see future recomp/decomp projects start shipping **Steam Cloud support by default**. Most of these ports are built by hobbyist developers who may not even know the original game's saves could sync — and for players, having their progress follow them between PC and Android (or between devices) is a huge quality-of-life feature. If you're working on a port and integrate Steamworks (or JavaSteam on Android), your game shows up in this index automatically — so building cloud sync in from the start is the easiest way to get featured here. Fingers crossed this index helps that conversation! 😄

The site has filters (platform, APK availability, confidence), a "New" tab for what was added in the last week, and a separate section for non-Steam cloud saves. It's available in Italian and English.

Feedback and suggestions welcome — if you know of ports that should (or shouldn't) be in the list, open an issue on GitHub!

---

## Dove postarlo (suggerimenti)

- **r/AndroidGaming** — pubblico più ampio, good fit per "android gaming tools"
- **r/EmulationOnAndroid** — molto pertinente ( emulatori, port, modding )
- **r/recomp** — se esiste ancora/è attivo, la community specifica del recomp (controlla prima le regole di self-promo)
- **r/Steam** — solo il tag "Steam Cloud" potrebbe interessare, ma off-topic per Android: eviterei

Consiglio: su Reddit evita il tono promozionale — il post sopra è scritto come condivisione utilità, con numeri e limiti dichiarati, che è il modo meglio ricevuto dai moderator. Controlla le regole di self-promo di ogni subreddit prima di postare (alcuni richiedono un thread di feedback o ban su 1 post ogni N giorni).