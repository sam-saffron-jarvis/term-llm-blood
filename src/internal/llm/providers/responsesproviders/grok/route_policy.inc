/* Startup-only inference gate. The caller still applies proxy policy and the
 * mounted route must pass Blood's discovery validation before submitting. */
// The proxy binding replaces ordinary local credentials, static headers
// and the local endpoint. Do not add secret resolution or mapping behavior.
int grok_config(json_t *root, json_t *entry, const char *model) {
    static const char *const keys[] = {
        "type", "enabled", "model", "allowed_models", "models", "fast_model",
        "base_url", "api_key", "credentials", "headers", NULL
    };
    if (!keys_are(entry,keys) || header_policy(entry) || !scalar_models(entry) || !strcmp(model,"fast")) return 0;
    if (!scoped_proxy_config_valid(root)) return 0;
    const char *configured = field(entry,"model"), *fast = field(entry,"fast_model");
    // The launch selector replaces the default for this binding, just as Go
    // applies its provider/model overrides before constructing the provider.
    // Any suffix on that selector is resolved only after scoped discovery.
    return configured && fast && (!*fast || provider_valid_model(fast));
}
