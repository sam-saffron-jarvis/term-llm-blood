#pragma once
#include "internal/codemode/code.h"

#define CM_RPC_SWARM "swarm.run"
#define CM_RPC_MAX_NAME 128 // matches installed profile custom identifiers
#define CM_RPC_MAX_ROSTER 64
#define CM_MAX_HOST_REPLY (2u * 1024u * 1024u - 1u) // MCP FFI output minus status byte

// Ordinary callable identifier, not an authority check. The caller must also
// require exact membership in the cell's roster and the live policy grant.
bool cm_rpc_name(const char *name, size_t len);
bool cm_rpc_swarm_op(const char *name, size_t len);
bool cm_rpc_request_name(const char *name, size_t len); // also admits CM_RPC_SWARM

// Interactive variant of cm_request: same tag, JSON shape, byte/depth and sequence
// limits, with validated profile names and the hidden team operation.
json_t *cm_bridge_request(const char *wire, size_t len, uint32_t expected);

// The host may ingest image data; only its projected handles reach the worker.
json_t *cm_rpc_host_reply(const char *wire, size_t len, bool typed);

// Parse an owned, bounded reply. Ordinary tools return {text,isError,timedOut};
// MCP returns {content,structuredContent?,isError?}. swarm.run returns
// {value:object}. All may instead return {error:string}.
// The caller checks the cell's cumulative reply limit before publishing it.
json_t *cm_rpc_reply(const char *wire, size_t len, bool typed);
