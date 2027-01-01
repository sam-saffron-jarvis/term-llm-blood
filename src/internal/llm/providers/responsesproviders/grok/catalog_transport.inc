/* Scoped Grok inference catalog, not the account or public catalog. The
 * already-admitted mount, bearer and turn deadline stay in the proxy snapshot. */
uint64_t term_grok_catalog(const uint8_t *mount, size_t n) {
    if (pv.running || pv.sdk || reviewing || pv.rebind || !delegated_codec_is("grok") || !delegated_provider_active() ||
        pv.delegated.phase != DELEGATED_READY || pv.delegated.grok_stage || !*pv.delegated.model ||
        strcmp(pv.delegated.model,pv.grok_launch) || !provider_allowed(pv.entry,pv.delegated.model) ||
        n < 2 || n >= sizeof pv.grok_mount || mount[0] != '/' || mount[n-1] == '/' || memchr(mount,0,n)) return 0;
    char url[sizeof pv.delegated.root + sizeof pv.grok_mount + sizeof "/models"];
    int end = snprintf(url,sizeof url,"%s%.*s",pv.delegated.root,(int)n,(const char *)mount);
    if (end < 1 || (size_t)end + sizeof "/models" > sizeof url || !img_valid_root(url)) return 0;
    memcpy(url+end,"/models",sizeof "/models");
    grok_save_mount(mount,n);
    pv.delegated.grok_stage = GROK_CATALOG_FETCH;
    return delegated_http(DELEGATED_CATALOG,url,NULL);
}

uint64_t term_grok_bind(const uint8_t *mount, size_t n, const uint8_t *model, size_t ml,
                             const uint8_t *effort, size_t el, uint64_t output_limit) {
    if (pv.running || pv.sdk || reviewing || pv.rebind || !delegated_codec_is("grok") || !delegated_provider_active() ||
        pv.delegated.phase != DELEGATED_READY || pv.delegated.grok_stage != GROK_CATALOG_RESOLVE ||
        n != strlen(pv.grok_mount) || memcmp(mount,pv.grok_mount,n) ||
        !ml || ml >= sizeof pv.delegated.grok_model || memchr(model,0,ml) ||
        el >= sizeof pv.delegated.grok_effort || (el && memchr(effort,0,el)) || output_limit > INT64_MAX) return 0;
    char id[sizeof pv.delegated.grok_model];
    memcpy(id,model,ml); id[ml] = 0;
    if (!provider_valid_model(id) || !provider_allowed(pv.entry,id)) return 0;
    memcpy(pv.delegated.grok_model,id,ml+1);
    if (el) memcpy(pv.delegated.grok_effort,effort,el);
    pv.delegated.grok_effort[el] = 0;
    pv.delegated.grok_limit = output_limit;
    pv.delegated.grok_stage = GROK_CATALOG_BOUND;
    return 1;
}
