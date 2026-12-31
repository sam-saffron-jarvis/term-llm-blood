/* Startup-only inference gate. The caller still applies d33 policy and the
 * mounted route must pass Blood's discovery validation before submitting. */
// The proxy binding replaces ordinary local credentials, static headers
// and the local endpoint. Do not add secret resolution or mapping behavior.
int b8h_grok_config(json_t *root, json_t *entry, const char *model) {
    static const char *const keys[] = {
        "type", "enabled", "model", "allowed_models", "models", "fast_model",
        "base_url", "api_key", "credentials", "headers", NULL
    };
    if (!keys_are(entry,keys) || header_policy(entry) || !scalar_models(entry) || !strcmp(model,"fast")) return 0;
    json_t *proxy = json_object_get(root,"proxy"), *providers = json_object_get(root,"providers");
    if (!proxy || *field(proxy,"tag") || ref_kind(field(proxy,"token"),1) ||
        selections(json_object_get(proxy,"providers"),providers,0) ||
        selections(json_object_get(proxy,"direct"),providers,1)) return 0;
    const char *configured = field(entry,"model"), *fast = field(entry,"fast_model");
    // The launch selector replaces the default for this binding, just as Go
    // applies its provider/model overrides before constructing the provider.
    // Any suffix on that selector is resolved only after scoped discovery.
    return configured && fast && (!*fast || pv_valid_model(fast));
}
