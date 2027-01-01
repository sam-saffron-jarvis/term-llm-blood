// A tool result must go back to the very same discovery-approved binding.
// Keep its bearer in the native command snapshot, never in Blood history.
#include <openssl/evp.h>

static void grok_save_mount(const uint8_t *mount, size_t n) {
    // term_delegated_submit has already checked the mount and its length.
    memcpy(pv.grok_mount, mount, n);
    pv.grok_mount[n] = 0;
}

const char *grok_session_id(void) {
    if (!pv.grok_session[0]) {
        unsigned char id[16];
        if (getrandom(id, sizeof id, 0) != sizeof id) return NULL;
        for (size_t i = 0; i < sizeof id; ++i)
            snprintf(pv.grok_session + i * 2, 3, "%02x", id[i]);
    }
    return pv.grok_session;
}

// credentials.delegatedIdentity uses the canonical *mounted* root, a zero
// separator and the scoped caller token. This is not a local account ID.
static int grok_principal(const uint8_t *mount, size_t n) {
    char root[sizeof pv.delegated.root];
    strcpy(root, pv.delegated.root);
    // img_valid_root permits only ASCII DNS labels or the loopback literal.
    int tls = !strncmp(root, "https://", 8);
    char *host = root + (tls ? 8 : 7);
    for (; *host && *host != '/' && *host != ':'; ++host)
        if (*host >= 'A' && *host <= 'Z') *host += 'a' - 'A';
    const char *port = tls ? ":443" : ":80";
    size_t len = strlen(port);
    if (!strncmp(host, port, len) && (!host[len] || host[len] == '/'))
        memmove(host, host + len, strlen(host + len) + 1);
    unsigned char digest[EVP_MAX_MD_SIZE];
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    int ok = ctx && EVP_DigestInit_ex(ctx, EVP_sha256(), NULL) &&
        EVP_DigestUpdate(ctx, root, strlen(root)) && EVP_DigestUpdate(ctx, mount, n) &&
        EVP_DigestUpdate(ctx, "", 1) &&
        EVP_DigestUpdate(ctx, pv.delegated.token, strlen(pv.delegated.token)) &&
        EVP_DigestFinal_ex(ctx, digest, NULL);
    EVP_MD_CTX_free(ctx);
    if (!ok) return 0;
    char line[sizeof("X-Grok-User-Id: proxy-") + 24] = "X-Grok-User-Id: proxy-";
    size_t offset = strlen(line);
    for (size_t i = 0; i < 12; ++i) snprintf(line + offset + 2*i, 3, "%02x", digest[i]);
    explicit_bzero(digest, sizeof digest);
    return add_header(line) == 0;
}

// Result 1: no native tool chain (normal discovery or existing SDK path).
// A longer result contains the exact mount and selection admitted this turn.
uint64_t term_grok_round(uint64_t followup, uint64_t ms, uint8_t *mount, size_t cap) {
    if (!delegated_codec_is("grok") || pv.running || pv.delegated.phase || pv.oc.active || !ms || ms > 86400000) return 0;
    if (!followup) {
        responses_replay_clear();
        explicit_bzero(&pv.grok_replay, sizeof pv.grok_replay);
        pv.grok_mount[0] = pv.grok_session[0] = 0;
        return 1;
    }
    if (!pv.grok_replay.phase) return pv.grok_mount[0] ? 0 : 1;
    const char *model = pv.grok_replay.grok_stage == GROK_CATALOG_BOUND ? pv.grok_replay.grok_model : pv.grok_replay.model;
    uint64_t now = opencode_ms();
    if (!now || reviewing || pv.rebind || !pv.sdk || strcmp(pv.name,pv.grok_replay.provider) ||
        !pv.grok_mount[0] || strcmp(pv.grok_launch, pv.grok_replay.model) ||
        !provider_allowed(pv.entry, pv.grok_launch) || !provider_allowed(pv.entry, model)) return 0;
    json_t *choice = json_pack("{s:s,s:s,s:s,s:s,s:I}","mount",pv.grok_mount,"selected",pv.grok_replay.model,
        "model",model,"effort",pv.grok_replay.grok_effort,"limit",(json_int_t)pv.grok_replay.grok_limit);
    size_t n = choice ? json_dumpb(choice,(char *)mount,cap,JSON_COMPACT) : 0;
    json_decref(choice);
    if (n < 2 || n > cap) return 0;
    pv.delegated = pv.grok_replay;
    explicit_bzero(&pv.grok_replay, sizeof pv.grok_replay);
    pv.delegated.deadline = now + ms;
    pv.delegated.phase = DELEGATED_READY;
    pv.sdk = 0;
    return n;
}
