BLOOD ?= blood
# Recipes change directory, so make a relative compiler path absolute.
override BLOOD := $(if $(findstring /,$(BLOOD)),$(abspath $(BLOOD)),$(BLOOD))
export BLOOD

.PHONY: build fetch

# Always run build.sh; Blood's own cache handles incremental builds.
build: fetch
	./build.sh

# Only reach for the network when the locked packages are not provisioned yet.
fetch:
	@cd src && { "$(BLOOD)" pkg fetch --frozen >/dev/null 2>&1 || "$(BLOOD)" pkg fetch; }
