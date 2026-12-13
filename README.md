# reco.ia — free cartoon Shorts for YouTube + Instagram

Ek topic do, ek short video ban ke YouTube **aur** Instagram Reel dono par upload ho jayi.
Sab kuch free chalta hai: koi paid server nahi, koi paid API nahi.

> **Roz ka kaam cloud par chalta hai (100% free GitHub Actions).**
> Roz 7:00 IST par 1 video banti hai, dono platform par jati hai, phir uska folder khud delete hota hai.
> Deploy aur dekh-rekh: `cloud/README.md`.

## About the channel

- **Naam:** reco.ia
- **Handle:** `@reco.ia` (Instagram live, YouTube par bhi yahi handle rakhna hai)
- **Kya milta hai:** har din ek chhoti video — AI tools, apps, tips aur recommendations.
  Har video cartoon style me banti hai.
- **Format:** 1080x1920 vertical, 30-55 second, English narration (`bm_lewis`), on-screen captions.

## How one video is made

```
topic (research / topics.txt)
  -> script (free LLM, 7-9 scenes + on-screen text + drawing keywords)
  -> voice (Kokoro local, free)      -> voice/NNN.wav + word timings
  -> autopost/paper.py (Pillow frames + ffmpeg) -> MP4 1080x1920
  -> YouTube Shorts upload -> Instagram Reel upload
```

## What a video looks like

- **Cartoon look (default `cartoon9x16`):** animated cartoon scenes browser me render hote hain
  (Node + headless Chromium). Script ke scenes ko style templates me convert karke player chalata hai.
- **Paper look (`paper9x16`):** aged cream paper, torn paper cards, pencil drawings jo live banti hain,
  40+ drawing, map pencil se. Pillow + ffmpeg se, no browser.
- **Map style (`atlas9x16`):** antique map documentary — pins, routes, real photos
  (Wikimedia/Openverse, free).
- **Music:** story ke mood se khud chunti hai (calm / mystery / epic / warm / cosmos).
  Fix karna ho to script me `"music": "epic"` likh do.
- **Photos:** `atlas9x16` par photos Wikimedia/Openverse se aati hain (free).
  `cartoon9x16` aur `paper9x16` me photos nahi lagti.
- **Speed:** ek 30-55s video ka render is PC par ~3-4 minute, GitHub runner par ~4-5 minute.

## Rules the robot follows

- Video tabhi "done" hoti hai jab YouTube **aur** Instagram dono par jaye. Ek platform fail ho
  to sirf wahi dobara try hota hai, dusra duplicate nahi hota. Dono done par folder khud delete.
- 1 upload/day per platform. Roz 7:00 IST, hafte ke 7 din. Backlog ek saath nahi jata.
- Weekly style trial `learnings.json` update karta hai, aur wo lessons agle script ke prompt me
  judte hain. Chuna gaya topic `topics_used.txt` me likha jata hai taaki repeat na ho.

## Setup (local, manual/test ke liye)

```bash
python --version   # 3.12+
node --version     # 20+
ffmpeg -version
```

Python packages:

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r cloud/requirements-cloud.txt
```

Node packages (sirf `cartoon9x16`/`atlas9x16` browser-render styles ke liye):

```bash
cd docmachine/studio
npm ci
./node_modules/.bin/playwright-core install --with-deps chromium-headless-shell
node bin/check.mjs --fetch   # Kokoro voice model download
```

Keys: `.env.example` copy karke `.env` banao. LLM chain: NVIDIA → OpenRouter → Groq → Gemini; jis provider ki key .env me hai wahi try hoga, pehla jo jawab de wahi chalega.

| Key | Kahan se |
|---|---|
| `NVIDIA_API_KEY` | build.nvidia.com → Settings → API Keys (free, `nvapi-` se shuru) |
| `OPENROUTER_API_KEY` (backup) | openrouter.ai → Keys (free models `:free` se khatam) |
| `GROQ_API_KEY` (backup) | console.groq.com → API Keys (free) |
| `GEMINI_API_KEY` (backup) | aistudio.google.com → API key (free; TTS wali hi key chalegi) |
| `ELEVENLABS_API_KEY` + `ELEVENLABS_VOICE_ID` (optional) | elevenlabs.io → Profile → API keys. Bina iske Kokoro chalega. |
| YouTube | Google Cloud → YouTube Data API v3 → OAuth Desktop client → `youtube_client_secret.json` project folder me |
| `IG_USER_ID` + `IG_ACCESS_TOKEN` | developers.facebook.com → app → Instagram product → long-lived token. IG account Business/Creator hona chahiye |

YouTube login (ek baar):

```bash
.venv/Scripts/python -m autopost.main auth
```

## Commands

Live (Atlas) commands:

| Command | Kaam |
|---|---|
| `.venv/Scripts/python -m autopost.main make-dm --topic "..."` | Sirf Atlas/cartoon video banao, upload nahi |
| `.venv/Scripts/python -m autopost.main auto --topic "..."` | Topic → research → script → voice → video → upload |
| `.venv/Scripts/python -m autopost.main auto --build-only` | Sirf video banao (upload nahi) |
| `.venv/Scripts/python -m autopost.main pick` | Ek auto-picked topic print karo |
| `.venv/Scripts/python -m autopost.main learn` | Style trial chalao, `learnings.json` update karo |
| `.venv/Scripts/python -m autopost.main topics` | Topic queue aur used topics dekho |

Scheduler (roz wala kaam, cloud isi ko chalata hai):

| Command | Kaam |
|---|---|
| `.venv/Scripts/python -m autopost.scheduler status` | Buffer + next slot dikhao |
| `.venv/Scripts/python -m autopost.scheduler build` | Buffer videos banao (upload nahi) |
| `.venv/Scripts/python -m autopost.scheduler catchup` | Owed upload (max 1/day) + buffer top-up |
| `.venv/Scripts/python -m autopost.scheduler tick` | Due video upload karo |
| `.venv/Scripts/python -m autopost.scheduler clean` | Purane posted videos hatao |

Har video `ready/<slug>/` me aati hai, saath me `meta.json`.

Legacy commands (`make`, `post`, `run`, `--legacy`) purane Pillow/HyperFrames renderer ke liye backup hain. Roz ka kaam unse nahi chalta.

Paper video alag se test karna ho to:

```bash
python -m autopost.paper docmachine/videos/<slug>            # full video
python -m autopost.paper docmachine/videos/<slug> --preview  # preview.mp4
```

## Cloud (roz wala asli system)

- Repo: private GitHub repo, workflow `.github/workflows/daily-video.yml`.
- Schedule: 2 slots a day (06:53, 18:13 IST). GitHub scheduled runs late aate hain ya drop ho jate hain, isliye fallback slot hai. Din me upload phir bhi ek hi (state check). Buffer target 3 videos.
- Free plan: mahine me ~450 minutes lagte hain (limit ~2,000). Koi paisa nahi.
- PC band ho tab bhi chalega. Is repo ka PC wala scheduled task mat lagao jab cloud on ho — warna duplicate upload ho sakta hai.
- Poori details: `cloud/README.md`.

## Dhyan rakho

- **YouTube limit:** 100 upload/day per project, aur hum roz 1 hi upload karte hain.
- **Instagram token:** ~60 din me expire hota hai (Feb 2027 tak valid hai), phir refresh karke `FACELESS_ENV` secret update karna padega.
- **YouTube token:** upload chalta rahe to khud refresh hota rahega. Lambe failure par PC se naya `youtube_token.json` bana kar `YT_TOKEN_JSON` secret update karna padega.
- **ElevenLabs:** free key par `402 paid_plan_required` aata hai isliye abhi Kokoro voice chal rahi hai. Key chal padi to ElevenLabs pehle try hoga, fail ho to Kokoro fallback.
- **GitHub schedule:** kabhi 15 min – 2 ghante late ho sakta hai. Buffer (3 videos) isiliye rakha hai taaki din miss na ho.
