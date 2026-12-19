# GMod Addon Backup

Keeps your Garry's Mod Workshop addons when they get deleted or hidden on Steam. For 64-bit Windows 10 and 11. You don't need to install anything else.

## Use it

1. Put `GMod Addon Backup.exe` in a permanent folder and open it.
2. Click **Turn on**. It now starts with Windows and keeps addons safe automatically, even with the window closed.

Addons removed from Steam are saved to a **GMod Addon Backup** folder on your desktop. Click **Change...** to use another folder, or **Scan** to check right away.

If Steam deletes a removed addon from your PC, select it, click **Put back in game**, and restart Garry's Mod.

Windows may warn that the app is from an unknown publisher, because it isn't code-signed.

## How it works

While an addon is still on Steam, the app protects your copy. Each addon file gets a second name (a hard link) in a `GModAddonVault` folder in your Steam library. Both names share the same data, so this takes no extra space. If Steam deletes its copy, yours is still there. Once an addon is removed from Steam, a full, ready-to-use copy is saved to your backup folder.

- While protection is on, new downloads are protected within about 5 minutes, and removed addons are checked for every hour while Steam is open.
- If you unsubscribe from an addon that is still public, its protected copy is removed at the next scan, so the space is freed.
- Copies of removed addons are kept until you delete them yourself. If you only delete the one in the backup folder, it is saved again at the next scan.
- Files already in the backup folder are never overwritten.
- **Put back in game** makes a full copy in `garrysmod/addons`.

## Limits

- It can't recover addons that were already gone before you turned it on.
- Only removed addons are saved to the backup folder. The protected copies of the others are on the same drive as your game, so they don't protect against drive failure.
- If OneDrive syncs your desktop, it will upload the backup folder too. Use **Change...** to avoid that.
- The Steam library must be on an NTFS drive, which is the Windows standard.
- Steam gives the same answer for deleted and hidden addons, so they are listed together. Friends-only, private and banned addons count as removed; unlisted ones don't.
- Addons installed by hand as folders in `garrysmod/addons` aren't checked, because they have no Workshop ID.

## Privacy

The app sends the Workshop IDs of your addons to Steam's public API to check whether they still exist. It sends nothing else and has no tracking.

## Update

Open the old version, click **Turn off** and close its window. Then replace the EXE, open the new one and click **Turn on**.

## Uninstall

Click **Turn off**, close the window, wait for any running scan to finish (about 15 seconds if there is none), then delete the EXE. Settings and logs are in `%LOCALAPPDATA%\GModAddonBackup`. Deleting `GModAddonVault` removes the protected copies for good. Your backup folder is left alone.

## Build from source

Needs Python 3.10 or newer on Windows. In the `source` folder:

```powershell
pip install pyinstaller
powershell -ExecutionPolicy Bypass -File build.ps1
```

Not affiliated with Valve or Facepunch Studios.
