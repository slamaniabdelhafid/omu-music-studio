# ops: running OMU on your own server

These scripts set up and run OMU on one small Ubuntu 24.04 server (web, API, worker, PostgreSQL, Redis,
Qdrant and the audio files). The GPU pod is rented only for a session. See `server/README.md` for each script.

**No secret, IP address, host name or personal path is in this folder.** Where the original setup had
one, there is a placeholder. Replace each with your own value before you use a script:

| Placeholder | Where | What to put there |
|---|---|---|
| `<REPO_SSH_URL>` | `server/lib.sh` (default of `OMU_REPO_URL`) | the SSH clone URL of your copy of this repository, for example `git@github.com:<you>/<repo>.git`. Or set `OMU_REPO_URL` in the environment instead |
| `<SERVER_ADMIN_ALIAS>` | `server/omu-tunnel.ps1`, `server/bootstrap.sh`, `admin/studio-noise-copy.sh` | the name of a `Host` entry in your PC's `~/.ssh/config` that logs in to the server as the admin user |
| `<SERVER_OPS_ALIAS>` | `server/deploy.sh`, `server/restore.sh`, and a message in `apps/api/src/omu/services/gpu_session.py` | the name of a `Host` entry that logs in with the ops key (the key with a forced command, for `deploy`, `status`, `logs`, `restart`) |

An example `~/.ssh/config` on your PC (all values are yours):

```
Host <SERVER_ADMIN_ALIAS>
    HostName <SERVER_HOST>
    User <SERVER_USER>
    IdentityFile ~/.ssh/<ADMIN_KEY>

Host <SERVER_OPS_ALIAS>
    HostName <SERVER_HOST>
    User omu
    IdentityFile ~/.ssh/<OPS_KEY>
```

`<SERVER_HOST>` is your server's address, `<SERVER_USER>` your admin login, and `<ADMIN_KEY>`/`<OPS_KEY>`
your private key files. None of them belong in the repository.

Defaults that are not personal and can stay: the install folder `/srv/omu` (change it with `OMU_HOME`),
the service user `omu`, and the systemd units in `server/units/`.

## Other folders
- `sql/`: read-only queries for an admin to look into the database (sessions, pods, stems, Studio noise).
- `admin/studio-noise-copy.sh`: copies ONE song's Studio takes into a private archive for a noise check.
  It reads only; the archive holds recordings, so keep it off the repository (`data/` is git-ignored).
- `pc/record-voice.ps1`: records one voice-dataset file from a USB microphone on a Windows PC and prints a
  level report. It writes into `data/voice/raw2/` next to the repository, which is git-ignored.

## The secrets the server needs
They live only in the server's `.env` (mode 600), never in git: see `.env.example` at the repository root
(the app secret, the LLM key for the DeepSeek endpoint, the RunPod key and the GPU service key).
