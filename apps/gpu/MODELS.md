# Models on the GPU host: what they are, where they come from, their licences

Model weights have their own licences, separate from the code that runs them. A licence
label on a model card is upstream metadata, not a conclusion, so every row records where it was
read and what is still open. The idea of this inventory comes from VoiceStudio; no code
was taken.

| Model | Used for | Source and revision | Weights licence (as labelled) | Evidence | Open questions |
|---|---|---|---|---|---|
| ACE-Step 1.5 DiT `acestep-v15-xl-turbo` (4B) | **never loaded:** requested at first, but **seen on a pod in S1 (2026-12-12): ACE-Step loaded `acestep-v15-turbo` (2B) while `xl-turbo` was asked; earlier songs: the same pinned commit and start setting, so almost certainly 2B too, not observed directly**. Not downloaded; four files, 19.95 GB at revision `d4a0b288` (HF API, 2026-12-12). Not this week (owner, 2026-12-12) | HF `ACE-Step/acestep-v15-xl-turbo` (redirects to `ACE-Music/acestep-v15-xl-turbo`), a separate repo | tagged MIT; the card says generated music may be used commercially; **no LICENSE file** | huggingface.co/ACE-Step/acestep-v15-xl-turbo (read 2026-11-24) | **open risk before publishing or commercial use** |
| ACE-Step 1.5 DiT `acestep-v15-turbo` (2B) | **what runs:** loaded in S1 (2026-12-12); now also the name OMU sends and records | HF `ACE-Step/Ace-Step1.5`, downloaded by ACE-Step at commit `ca1e85f` | tagged MIT; **no LICENSE file** | huggingface.co/ACE-Step/Ace-Step1.5 (read 2026-11-24); HF discussion 27 | **open risk before publishing or commercial use** |
| ACE-Step 1.5 DiT `acestep-v15-xl-sft` | a later A/B, deferred (owner, 2026-11-24: no XL until the first A/B result) | same | MIT (same card) | same | same |
| ACE-Step 5 Hz LM `acestep-5Hz-lm-1.7B` | caption/lyrics "thinking" | same; derived from Qwen3-1.7B | MIT on the ACE-Step card | same | Qwen3's own licence (Apache-2.0 upstream) to confirm on the LM's card |
| Demucs `htdemucs_ft` | stems of the chosen take | `demucs` 4.1.0 (pip), weights from Meta's release URLs | **not stated** | github.com/facebookresearch/demucs README (code: MIT); that repo is archived (last commit 2023-11-16). PyPI 4.1.0 (2026-07-11) is published from the maintained fork github.com/adefossez/demucs (read 2026-10-21, docs/repo-review.md) | **Unresolved**: fine for private use; check before any distribution |
| Whisper `large-v3` (CTranslate2) | transcribing sung or hummed audio | HF `Systran/faster-whisper-large-v3` | MIT | huggingface.co/Systran/faster-whisper-large-v3 (read 2026-10-18) | none known |

Code on the host: ACE-Step (MIT), omu-gpu (this repo), torch (BSD-3), demucs code (MIT),
faster-whisper and ctranslate2 (MIT), FastAPI (MIT), uvicorn (BSD-3).

**Which DiT ran (from ACE-Step's code at `ca1e85f`):** ACE-Step loads one DiT, `ACESTEP_CONFIG_PATH`
(default `acestep-v15-turbo`), which `start.sh` never set; a request for a model that isn't loaded falls
back to the loaded one with a log line. So the songs so far were most likely made with the 2B turbo, not
the XL turbo the labels say. Unverified on a pod: ACE-Step's log or its result's `dit_model` settles it.

**Licence:** the weights' licence is not formally settled (no LICENSE file in the weights repos;
GitHub issue 1392 open). Recorded as an open risk before publishing or commercial use; see `NOTICES.md`.

**Superseded:** the note that none of these weights had run: generation has run on a rented RTX 4090
since 2026-10-31.
