/* SPDX-License-Identifier: GPL-3.0-only
 * Crimson Desert Multiplayer, Copyright (C) 2026 ByJunter.
 * Fork modifications, Copyright (C) 2026 BreakNeck LLC.
 * Upstream public API, unmodified except for this attribution.
 * https://github.com/itschaoticdev/cdmp/blob/2371474f65b2571739c75b9e3cb29c81d6bd273e/include/cdmp_plugin.h
 * See ../GameKit/LICENSE for the accompanying GNU GPL version 3.
 */
/* cdmp_plugin.h - Crimson Desert Multiplayer (CDMP) plugin API, version 1 (CDMP 0.5.114 and newer).
 *
 * Lets another .asi mod use the CDMP co-op link: know whether a co-op session is up and who the other
 * player is, send its own data to the other player's copy of the same plugin, and hear about session
 * and world changes. Plain C, no CDMP code to link: the functions are exported by cdmp.asi and looked
 * up at run time, so a plugin also loads (and simply does nothing) when CDMP is not installed.
 *
 *   #include "cdmp_plugin.h"
 *   static cdmp_api g_cdmp;
 *   ...
 *   if (cdmp_load(&g_cdmp) && g_cdmp.api_version() >= 1) {
 *       g_cdmp.register_channel("mymod.sync", on_message, NULL);
 *       g_cdmp.add_event_listener(on_event, NULL);
 *   }
 *   ...
 *   g_cdmp.send("mymod.sync", data, len);
 *
 * Call cdmp_load after cdmp.asi is loaded: ASI loaders load mods in name order, so do it from your own
 * thread or first game tick, not from DllMain (cdmp_load retries are cheap).
 *
 * THREADS: every callback (messages and events) runs on CDMP's network thread, one at a time, never on the
 * game's thread. Keep callbacks short (no waiting, no game calls that need the game thread): copy the data
 * and hand it to your own code. All exported functions may be called from any thread, also from inside a
 * callback.
 *
 * SAFETY: a crash (access violation, C++ exception...) inside a callback is caught; that channel or listener
 * is then switched off and logged in cdmp.log, and the game and co-op keep running.
 *
 * LIMITS: channel names 1-32 of A-Z a-z 0-9 . _ - (use "yourmod.something"); 64 channels in all; a message
 * carries at most 16 KB; at most 30 messages a second per channel and 64 KB a second for all plugins together;
 * up to 256 messages wait while the link is busy. Messages arrive reliably and once; their order is kept per
 * sender as far as the link allows (send a sequence number if order matters to you). A message for a channel
 * the other side has not registered is dropped there quietly. CDMP co-op is two players: "the other player"
 * is the host for a guest and the guest for the host.
 */
#ifndef CDMP_PLUGIN_H
#define CDMP_PLUGIN_H

#ifdef __cplusplus
extern "C" {
#endif

#define CDMP_PLUGIN_API_VERSION 1

/* Result codes (0 = done). */
#define CDMP_OK 0
#define CDMP_ERR_BAD_NAME (-1)       /* channel name empty, too long or with other characters */
#define CDMP_ERR_TAKEN (-2)          /* another plugin registered that channel */
#define CDMP_ERR_FULL (-3)           /* 64 channels / listeners already, or 256 messages waiting */
#define CDMP_ERR_NOT_CONNECTED (-4)  /* no co-op session right now: nothing was sent */
#define CDMP_ERR_TOO_BIG (-5)        /* message over 16 KB */
#define CDMP_ERR_RATE (-6)           /* over the rate limit: try again a little later */
#define CDMP_ERR_NOT_REGISTERED (-7) /* send/unregister on a channel this game has not registered */
#define CDMP_ERR_BAD_ARG (-8)        /* NULL callback, NULL data with a length... */

/* Events. */
#define CDMP_EVENT_CONNECTED 1      /* a co-op session with the other player is up (peer name known) */
#define CDMP_EVENT_DISCONNECTED 2   /* it ended (the other player left, the link was lost) */
#define CDMP_EVENT_PEER_CHANGED 3   /* someone else is on the other side now (rejoined or replaced) */
#define CDMP_EVENT_WORLD_ENTERED 4  /* our own player is in the world (after a load) */
#define CDMP_EVENT_WORLD_LEFT 5     /* our own player left the world (loading screen, menu) */

/* data is valid only during the call. */
typedef void (*cdmp_message_fn)(const char* channel, const unsigned char* data, unsigned int len, void* user);
typedef void (*cdmp_event_fn)(int event, void* user);

/* The exports of cdmp.asi. */
typedef int (*cdmp_api_version_fn)(void);
typedef const char* (*cdmp_mod_version_fn)(void);  /* "0.5.114" */
typedef int (*cdmp_flag_fn)(void);                 /* is_connected / is_host / in_world: 1 or 0 */
typedef int (*cdmp_peer_name_fn)(char* buf, int size); /* copies the other player's name (UTF-8, NUL ended);
                                                          returns its length, 0 when not connected */
typedef int (*cdmp_register_channel_fn)(const char* name, cdmp_message_fn fn, void* user);
typedef int (*cdmp_unregister_channel_fn)(const char* name);
typedef int (*cdmp_send_fn)(const char* channel, const void* data, unsigned int len);
typedef int (*cdmp_listener_fn)(cdmp_event_fn fn, void* user);

typedef struct cdmp_api {
    cdmp_api_version_fn api_version;
    cdmp_mod_version_fn mod_version;
    cdmp_flag_fn is_connected;
    cdmp_flag_fn is_host;
    cdmp_flag_fn in_world;
    cdmp_peer_name_fn peer_name;
    cdmp_register_channel_fn register_channel;
    cdmp_unregister_channel_fn unregister_channel;
    cdmp_send_fn send;
    cdmp_listener_fn add_event_listener;
    cdmp_listener_fn remove_event_listener;
} cdmp_api;

#if defined(_WIN32) && !defined(CDMP_PLUGIN_NO_LOADER)
#include <windows.h>
/* Fills *api from the loaded cdmp.asi. Returns 1 when every function was found, else 0 (CDMP not loaded, or
   older than API 1). */
static int cdmp_load(cdmp_api* api) {
    HMODULE m = GetModuleHandleW(L"cdmp.asi");
    if (!m || !api) return 0;
#define CDMP_GET(field, name) *(FARPROC*)&api->field = GetProcAddress(m, name); if (!api->field) return 0
    CDMP_GET(api_version, "cdmp_api_version");
    CDMP_GET(mod_version, "cdmp_mod_version");
    CDMP_GET(is_connected, "cdmp_is_connected");
    CDMP_GET(is_host, "cdmp_is_host");
    CDMP_GET(in_world, "cdmp_in_world");
    CDMP_GET(peer_name, "cdmp_peer_name");
    CDMP_GET(register_channel, "cdmp_register_channel");
    CDMP_GET(unregister_channel, "cdmp_unregister_channel");
    CDMP_GET(send, "cdmp_send");
    CDMP_GET(add_event_listener, "cdmp_add_event_listener");
    CDMP_GET(remove_event_listener, "cdmp_remove_event_listener");
#undef CDMP_GET
    return 1;
}
#endif

#ifdef __cplusplus
}
#endif

#endif /* CDMP_PLUGIN_H */
