# Privacy: what CDMP sends, and where

CDMP (the mod `cdmp.asi` and the CDMP launcher) is run by BreakNeck LLC, a Minnesota limited liability company (maintainer: itschaoticdev, Discord:
https://discord.gg/wv3TCdW7b4). It has no accounts, no ads and no analytics. This page lists
every connection it makes. It describes the code in this repository; if the code and this
page disagree, the code is wrong or this page is out of date. Please tell us.

## 1. Playing together

- **Relay (room codes, the default):** your game sends its co-op traffic to the CDMP relay
  (`66.51.99.113`, UDP 37020), which passes it to the other players in your room. The relay sees
  your IP address and port while you play, to forward packets and to limit abuse. It keeps them
  in memory only and does not write them to disk; its log has only totals (rooms, packets).
  The game traffic is encrypted with a key made from the room code; the relay does not have the
  room code.
- **Steam transport (optional):** traffic goes through Steam networking to the other player,
  who then knows your Steam ID.
- **The other player** sees your player name (`player_name` in `cdmp.ini`) and your character. Since 0.5.114 your game also tells theirs which other mods it runs (file names of the other `.asi` mods and of mod DLLs next to the game exe, with their sizes and a hash of each file), so the two lists can be compared; this goes only to the other player, not to us. Plugins (other mods using the CDMP plugin API) can send their own data to the other player's copy of the same plugin.

## 2. Public room list (off by default)

Only if the host ticks "List my game publicly" (`[relay] public=1`): the room's name, code,
player count, game build and mod version go to `cdmp.breakneckhosting.com/api/rooms` and are
shown to everyone in the launcher and in the CDMP Discord (#find-co-op-partner) until the room
closes. The server keeps the host's IP address in memory to limit how many rooms one address
can list; it is never shown.

## 3. Live log (ON by default)

While you play, the mod sends its log (`bin64\cdmp.log`) every few seconds over HTTPS to
`cdmp.breakneckhosting.com/api/live`, and after a crash the end of the last log once more
(`/api/report`). This is how most bugs in CDMP get found.

- **What is in it:** your player name, whether you host or join, the mod version, the game
  build, a random session id, and the mod's log lines (game events, positions in the game world,
  errors, network statistics). **Room codes are removed before sending.**
- **What the server adds:** your **IP address** (written at the top of the stored log), and the
  time.
- **Where it goes:** stored on the CDMP server, readable by the maintainer. A short notice
  ("live session" with your player name and role, and any error lines) is posted to private
  staff channels on Discord (the maintainer's, and #live-logs in the CDMP Discord, staff only).
- **Turn it off:** untick "Share my log live with the CDMP developer while playing" in the
  launcher, or set `live_log=0` under `[report]` in `bin64\cdmp.ini`.

## 4. Send logs (only when you press it)

The launcher's **Send logs** button sends the end of `cdmp.log`, the probe's `cdmp_report.txt`,
`cdmp.ini` (room code removed), your note and the contact name you type (optional) to
`cdmp.breakneckhosting.com/api/report`. The server stores them with your IP address and posts
them to the private staff channels above (#crash-reports in the CDMP Discord).

## 5. Packet capture (only if the developer asks for yours)

To fix some bugs the maintainer needs a recording of the game's own network messages for one
session (the mod's `cdmp_packets_<date>.bin`). Since 0.5.113 this only happens for players the
maintainer has named on the server, usually after you report a bug:

- At game start the mod asks `cdmp.breakneckhosting.com/api/capture/want` (with your player name,
  host/guest, mod version and game build) whether your session is wanted. For almost everyone the
  answer is no and nothing else happens.
- If yes, that session is recorded (the log says so) and sent **at your next start**, compressed, to
  `/api/capture`. Then the files are deleted from your PC.
- **What is in it:** the messages between your game and the game's server for that session:
  what your character, its horse and the enemies around do, and where (positions, actions, loads),
  item and quest messages. No passwords, no chat, nothing from outside the game.
- **What the server adds:** your IP address (not kept in the stored capture), and the time.
  The capture is readable by the maintainer only; a short notice goes to a private staff channel.
- **Turn it off:** `capture=0` under `[report]` in `bin64\cdmp.user.ini`, or turn off the live log.

## 6. Updates

The launcher and the mod download the signed update list
(`cdmp.breakneckhosting.com/update/manifest.txt`) and, when there is a newer version, the new
files. Like any web request, the web server sees your IP address. Turn off automatic updates
with the launcher's "Update automatically" box or `auto=0` under `[update]` in `cdmp.ini`.

## How long, and deleting it

Logs and reports are kept until the maintainer deletes them; there is no automatic expiry yet.
To have your logs deleted, open a ticket in the CDMP Discord (#open-a-ticket) with your player
name and roughly when you played.

## Not collected

No passwords, no payment data, no files other than those named above, nothing from your saves.
CDMP never touches your Steam account, Steam Cloud or the game's store.

## Law

This policy is governed by the laws of the State of Minnesota, USA.
