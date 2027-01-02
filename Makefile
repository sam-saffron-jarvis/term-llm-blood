BLOOD ?= blood
GO_CHECKOUT ?= ../term-llm
FRONTEND_STAMP := frontend/node_modules/.term-llm-install-stamp
# Recipes change directory, so make a relative compiler path absolute.
override BLOOD := $(if $(findstring /,$(BLOOD)),$(abspath $(BLOOD)),$(BLOOD))
export BLOOD

.PHONY: build fetch web-assets test layout verify frontend frontend-deps frontend-check update-web

# Always run scripts/build.sh; Blood's own cache handles incremental builds.
build: fetch web-assets
	@./scripts/build.sh

# Only reach for the network when the locked packages are not provisioned yet.
fetch:
	@cd src && { "$(BLOOD)" pkg fetch --frozen >/dev/null 2>&1 || \
		{ echo "Fetching Blood packages" >&2; "$(BLOOD)" pkg fetch; }; }

# Rebuild the chat UI with Vite so the binary never embeds a stale one. It takes
# under a second, and assets.inc is only rewritten when its contents change.
web-assets: frontend-deps
	@echo "Building web UI (Vite)" >&2
	@python3 -B scripts/generate/web_assets.py

# Native Blood tests, then the CLI tests. ARGS narrows the run to matching CLI
# tests: make test ARGS="tests/proxy". See scripts/test.py --help.
test: build
	$(if $(strip $(ARGS)),,./scripts/build.sh test)
	python3 -B scripts/test.py $(ARGS)

layout:
	python3 -B scripts/check_layout.py

verify: build
	./scripts/verify.sh

# Build the mirrored frontend locally with Vite and refresh embedded web assets
# and dependency notices. Works standalone without an external Go checkout.
frontend: frontend-deps
	npm --prefix frontend run build

frontend-deps: $(FRONTEND_STAMP)

$(FRONTEND_STAMP): frontend/package.json frontend/package-lock.json
	npm --prefix frontend ci
	@touch $@

# Verify checked-in assets.inc and WEB-NOTICES.md match local frontend sources.
frontend-check: frontend-deps
	python3 -B scripts/generate/web_assets.py --check

# Mirror latest frontend/, src/internal/serveui/static/ and emoji fixtures from
# the upstream Go checkout, then build locally with Vite and refresh assets.
# Override the source path with GO_CHECKOUT=/path/to/term-llm; pass flags such
# as ARGS="--check" or ARGS="--no-build" via ARGS.
update-web:
	python3 -B scripts/generate/sync_web.py "$(GO_CHECKOUT)" $(ARGS)
