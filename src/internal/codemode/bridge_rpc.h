#pragma once
#include "internal/codemode/code.h"

#define CM_RPC_SWARM "swarm.run"
#define CM_RPC_MAX_NAME 128 // matches installed profile custom identifiers
#define CM_RPC_MAX_ROSTER 64

// Ordinary callable identifier, not an authority check. The caller must also
// require exact membership in the cell's roster and the live policy grant.
bool cm_rpc_name(const char *name, size_t len);
bool cm_rpc_request_name(const char *name, size_t len); // also admits CM_RPC_SWARM

// Interactive variant of cm_request: same tag, JSON shape, byte/depth and sequence
// limits, with validated profile names and the hidden team operation.
json_t *cm_bridge_request(const char *wire, size_t len, uint32_t expected);

// Parse an owned, bounded reply. Ordinary tools return {text,isError,timedOut};
// swarm.run returns {value:object}. Either may instead return {error:string}.
// The caller checks the cell's cumulative reply limit before publishing it.
json_t *cm_rpc_reply(const char *wire, size_t len, bool typed);
