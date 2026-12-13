"""The Windows folder picker behind the Folder box's Browse button (owner 4 Dec 2026: "click the folder thing, get a
folder selector dialogue so i can select a folder and not have to type it").

POST /api/pick-folder {start?} opens the system's own folder dialog on the owner's desktop (pwsh 7, so the modern
Explorer-style one), on top of every window, starting in `start` when that is an existing folder. It answers
{folder: "F:/x/y"} or {folder: null} when the owner cancels. One dialog at a time: a second click while one is open
gets {busy: true} instead of a second window. The start folder travels in an environment variable, never in the
command text, so no path can run code.
"""
from __future__ import annotations

import base64
import os
import subprocess
import threading
from pathlib import Path

import onpath

WAIT_S = 900        # the owner may leave the dialog open a while; after this the hub gives up on it

SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.Application]::EnableVisualStyles()
Add-Type @'
using System; using System.Runtime.InteropServices;
public static class HubFront {
  [DllImport("user32.dll")] static extern IntPtr FindWindow(string c, string t);
  [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr a, int x, int y, int w, int hh, uint f);
  [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] static extern void keybd_event(byte k, byte s, uint f, UIntPtr e);
  public static void Unlock() { keybd_event(0x12, 0, 0, UIntPtr.Zero); keybd_event(0x12, 0, 2, UIntPtr.Zero); }
  // the dialog: always on top, then in front with the keyboard. The Alt tap that lets a background process take the
  // front is done once BEFORE the dialog opens (Unlock); tapped while the dialog is up, it can close it as Cancel.
  public static bool Raise(string title) {
    IntPtr h = FindWindow("#32770", title);
    if (h == IntPtr.Zero) return false;
    SetWindowPos(h, new IntPtr(-1), 0, 0, 0, 0, 0x0003);
    SetForegroundWindow(h);
    return true;
  }
}
'@
$title = 'Folder for the agent'
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true; $owner.ShowInTaskbar = $false; $owner.Opacity = 0
$owner.StartPosition = 'CenterScreen'; $owner.Width = 1; $owner.Height = 1
$owner.Show(); [HubFront]::Unlock(); $owner.Activate()
$d = New-Object System.Windows.Forms.FolderBrowserDialog
$d.Description = $title
$d.UseDescriptionForTitle = $true
$start = $env:HUB_PICK_START
if ($start -and (Test-Path -LiteralPath $start -PathType Container)) { $d.InitialDirectory = $start }
# the modal dialog's own message loop runs this timer: raise the dialog as soon as it exists (a few tries)
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 100
$script:tries = 0
$timer.Add_Tick({ $script:tries++; if ([HubFront]::Raise($title) -or $script:tries -gt 30) { $timer.Stop() } })
$timer.Start()
$r = $d.ShowDialog($owner)
$timer.Dispose()
$owner.Close()
if ($r -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($d.SelectedPath) }
"""

_lock = threading.Lock()


class PickError(RuntimeError):
    """The dialog could not be shown (no pwsh, it crashed or timed out)."""


def shell() -> str:
    exe = onpath.which('pwsh') or r'C:\Program Files\PowerShell\7\pwsh.exe'
    if not Path(exe).exists():
        raise PickError('PowerShell 7 (pwsh) not found: the folder picker needs it')
    return exe


def command() -> list:
    """pwsh with the script as -EncodedCommand: piped in on stdin, PowerShell reads it line by line and a multi-line
    block (the Add-Type here-string) silently ends the run before any dialog shows."""
    enc = base64.b64encode(SCRIPT.encode('utf-16-le')).decode('ascii')
    return [shell(), '-NoProfile', '-NonInteractive', '-STA', '-EncodedCommand', enc]


def pick(start: str | None = None, run=subprocess.run) -> dict:
    """Show the dialog and wait for the owner. {folder} (forward slashes) or {folder: None} on cancel; {busy: True}
    while another dialog is open."""
    if not _lock.acquire(blocking=False):
        return {'folder': None, 'busy': True}
    try:
        env = {**os.environ, 'HUB_PICK_START': str(start or '').strip()}
        try:
            p = run(command(), env=env,
                    capture_output=True, text=True, encoding='utf-8', timeout=WAIT_S,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except subprocess.TimeoutExpired:
            raise PickError('the folder dialog was open too long; try again') from None
        if p.returncode != 0:
            raise PickError(f'the folder dialog failed: {(p.stderr or "").strip()[-300:] or p.returncode}')
        out = (p.stdout or '').strip()
        return {'folder': out.replace('\\', '/') if out else None}
    finally:
        _lock.release()
