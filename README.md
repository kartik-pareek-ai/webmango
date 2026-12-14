# Web Mango — free animated Shorts for YouTube + Instagram

Ek button dabao (`START.bat`), ek animated short video ban ke YouTube **aur**
Instagram Reel dono par upload ho jayi. Sab kuch **local PC** pe chalta hai —
koi cloud server nahi, koi paid API nahi.

## Start button (daily use)

`START.bat` double-click karo. Ye khud ye sab karta hai:

1. **Topic research** — 182 pre-checked true-story ideas (history, science,
   animals, space, money, myths... koi bhi field) + trending headlines se
   ek topic chunta hai, Wikipedia se uska research note nikalta hai.
2. **Script** — free LLM se 7-9 scene ka storyboard (hook → payoff → CTA).
3. **Video** — ANIMA engine: code-drawn animation, characters, lip-sync,
   karaoke captions, entity cards (tool/site mention pe screenshot/clip).
   ~5-10 minute me ready.
4. **Upload** — YouTube Shorts + Instagram Reel.

## About the channel

- **Naam:** Web Mango (existing YouTube channel reuse — purana manga video rehne diya hai)
- **Handle:** YouTube par jo bhi set kiya; Instagram account `@reco.ia`
- **Kya milta hai:** har video ek animated story — koi bhi topic, koi bhi field.
- **Format:** 1080x1920 vertical, ~40 second, English narration (edge-tts),
  on-screen karaoke captions.

## How one video is made

```
topic (idea-bank.md 182 ideas + trends + Wikipedia research)
  -> storyboard (free LLM: NVIDIA -> OpenRouter -> Groq -> Gemini -> Pollinations)
  -> voice (edge-tts, free, real word timings)
  -> anima/scripts/anima.py build -> MP4 1080x1920
  -> entity cards overlay (tool/site mention -> screenshot/stock clip)
  -> YouTube Shorts upload -> Instagram Reel upload
```

## Setup (ek baar)

1. `.env.example` copy karke `.env` banao; kam se kam ek LLM key bharo
   (`GROQ_API_KEY` sabse aasan free option — console.groq.com).
2. YouTube + Instagram credentials bharo (`.env.example` me comments hain).
3. `START.bat` dabao — bas.

Aur commands (manual):
- `python -m autopost.scheduler status` — buffer aur agla slot dekho
- `python -m autopost.scheduler once` — START.bat ka hi kaam (bina pause ke)
- `python -m autopost.scheduler catchup` — PC on hote hi missed upload + buffer
- `python -m autopost.anima_pipeline "topic"` — bina upload ke sirf video banao

## What a video looks like

- **ANIMA animation (`PIPELINE=anima`, default):** code-drawn 2D cartoon —
  puppet characters jo walk/talk/wave karte hain, lip-sync, camera moves
  (push-in, pan, crash-zoom), karaoke word captions. Style LLM choose karta
  hai (`2d-flat-explainer`, `2d-anime`, `paper-cutout`...).
- **Entity cards:** jab narration me koi real tool/app/site/company aaye,
  usi word ke time upar uska screenshot (official site) ya stock clip aata
  hai — dark label bar ke saath. `PEXELS_API_KEY`/`PIXABAY_API_KEY` ho to
  real video clip, warna screenshot/text card.
- **B-roll:** LLM chahe to kisi scene me real stock footage daal sakta hai
  (Pexels/Pixabay), baaki scenes animated rehte hain.
- **Speed:** ek ~40s video is PC par ~5-10 minute me ready.

## Rules the robot follows

- Video tabhi "done" hoti hai jab YouTube **aur** Instagram dono par jaye. Ek platform fail ho
  to sirf wahi dobara try hota hai, dusra duplicate nahi hota. Dono done par folder khud delete.
- `START.bat` se jitni baar chaho video banao+upload karo; `catchup` scheduled task se
  PC on hote hi missed upload cover karta hai. Chuna hua topic `topics_used.txt` me
  likha jata hai taaki repeat na ho (idea-bank ke 182 topics bhi same list me count hote hain).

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
