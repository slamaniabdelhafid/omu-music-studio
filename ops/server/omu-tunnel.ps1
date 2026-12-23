# OMU: open the SSH tunnel to the server so http://localhost:3000 works on this PC
#. Load it once per session, or from your profile:
#   . .\ops\server\omu-tunnel.ps1
#   omu-tunnel
# Needs the "<SERVER_ADMIN_ALIAS>" entry in ~/.ssh/config.
# Closing it (Ctrl+C) or the PC sleeping doesn't stop songs: they run on the server.
function omu-tunnel {
    param([string]$HostAlias = "<SERVER_ADMIN_ALIAS>")
    foreach ($port in 3000, 8000) {
        if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) {
            Write-Error "Port $port is already in use on this PC (is the local OMU stack running?). Stop it first."
            return
        }
    }
    Write-Host "Tunnel to $HostAlias open: http://localhost:3000 (Ctrl+C closes it; songs keep running on the server)."
    ssh -N -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -o ExitOnForwardFailure=yes `
        -L 3000:127.0.0.1:3000 -L 8000:127.0.0.1:8000 $HostAlias
}
