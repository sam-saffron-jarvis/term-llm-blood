/* Startup-only inference gate. The caller still applies d33 policy and the
 * mounted route must pass Blood's discovery validation before submitting. */
static int b8h_grok_effort_suffix(const char *id, size_t len) {
    // Go's delegated Grok resolver may need a catalog to distinguish these
    // suffixes from literal IDs; leave either interpretation to the SDK.
    static const char *const efforts[] = {"-none", "-minimal", "-low", "-medium", "-high", "-xhigh", "-max", NULL};
    for (size_t i=0; efforts[i]; ++i) {
        size_t n=strlen(efforts[i]);
        if (n<=len && !memcmp(id+len-n,efforts[i],n)) return 1;
    }
    return 0;
}

// The proxy binding replaces ordinary local credentials, static headers
// and the local endpoint. Do not add secret resolution or mapping behavior.
int b8h_grok_config(json_t *root, json_t *entry, const char *model) {
    static const char *const keys[] = {
        "type", "enabled", "model", "allowed_models", "models", "fast_model",
        "base_url", "api_key", "credentials", "headers", NULL
    };
    if (!keys_are(entry,keys) || header_policy(entry) || !strcmp(model,"fast")) return 0;
    json_t *proxy = json_object_get(root,"proxy"), *providers = json_object_get(root,"providers");
    if (!proxy || *field(proxy,"tag") || ref_kind(field(proxy,"token"),1) ||
        selections(json_object_get(proxy,"providers"),providers,0) ||
        selections(json_object_get(proxy,"direct"),providers,1)) return 0;
    const char *configured = field(entry,"model"), *fast = field(entry,"fast_model");
    if (!configured || !fast || (*fast && !pv_valid_model(fast))) return 0;
    return !b8h_grok_effort_suffix(configured,strlen(configured)) &&
           !b8h_grok_effort_suffix(model,strlen(model));
}
