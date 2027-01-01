.DEFAULT_GOAL := build
.PHONY: build test demo smoke ablation verify

CMAKE_FLAGS ?=
JOBS ?= 3
PYTHON ?= python3
OUT ?= runs
ifeq ($(shell uname -s),Darwin)
OPENSSL_ROOT_DIR ?= $(shell for p in /opt/homebrew/opt/openssl@3 /usr/local/opt/openssl@3 /opt/homebrew/opt/openssl /usr/local/opt/openssl; do if test -f "$$p/include/openssl/evp.h"; then echo "$$p"; break; fi; done)
endif
ifneq ($(OPENSSL_ROOT_DIR),)
export OPENSSL_ROOT_DIR
endif

build:
	cmake -S . -B build -DCMAKE_BUILD_TYPE=Release $(CMAKE_FLAGS)
	cmake --build build --parallel $(JOBS)

test: build
	cd build && ctest --output-on-failure

demo: build
	$(PYTHON) scripts/demo.py

smoke: build
	$(PYTHON) scripts/experiments.py smoke --out "$(OUT)/smoke"

ablation: build
	$(PYTHON) scripts/experiments.py ablation --out "$(OUT)/ablation"
	$(PYTHON) scripts/table.py --out "$(OUT)/ablation"
	$(PYTHON) scripts/plot.py --out "$(OUT)/ablation" --tex-only

verify: test
	$(PYTHON) scripts/verify.py
