BLOOD ?= blood
# Recipes change directory, so make a relative compiler path absolute.
override BLOOD := $(if $(findstring /,$(BLOOD)),$(abspath $(BLOOD)),$(BLOOD))
export BLOOD

.PHONY: build fetch test layout verify

# Always run scripts/build.sh; Blood's own cache handles incremental builds.
build: fetch
	./scripts/build.sh

# Only reach for the network when the locked packages are not provisioned yet.
fetch:
	@cd src && { "$(BLOOD)" pkg fetch --frozen >/dev/null 2>&1 || "$(BLOOD)" pkg fetch; }

# make test ARGS="tests/proxy"; see scripts/test.py --help.
test:
	python3 -B scripts/test.py $(ARGS)

layout:
	python3 -B scripts/check_layout.py

verify:
	./scripts/verify.sh
