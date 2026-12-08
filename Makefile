# NYC 311 Lakehouse: make targets.
# Written for GNU Make 3.81, the macOS default: no .ONESHELL, so every recipe line runs in its own
# shell and multi-line shell logic uses backslash continuations.

PROFILE_NOTEBOOK := notebooks/01_profile_sample.ipynb
PROFILE_SAMPLE   := data/sample/erm2-nwe9_2026-01-01_2026-02-01.jsonl
PROFILE_OUTPUT   := data/profile/01_profile_sample.executed.ipynb

.DEFAULT_GOAL := help
.PHONY: help profile

help: ## Show the available targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  %-16s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# Executes the notebook in a fresh kernel and writes the executed copy under data/ (git-ignored).
# --output must be absolute: nbclient resolves a relative path against notebooks/.
profile: ## Execute the profiling notebook into data/profile/ (needs the January sample)
	@test -f $(PROFILE_SAMPLE) || { \
	  echo "Missing $(PROFILE_SAMPLE). Download it first: uv run python -m ingestion.download_sample (needs NYC_OPEN_DATA_APP_TOKEN)." >&2; exit 1; \
	}
	@mkdir -p $(dir $(PROFILE_OUTPUT))
	JUPYTER_PREFER_ENV_PATH=1 uv run --locked jupyter-execute --kernel_name=python3 --timeout=600 --output=$(CURDIR)/$(PROFILE_OUTPUT) $(PROFILE_NOTEBOOK)
	@echo "Executed copy: $(PROFILE_OUTPUT)"
