.PHONY: test frontend check run desktop hosted container-check
PYTHON := .venv/bin/python

test:
	$(PYTHON) scripts/check.py

frontend:
	npm --prefix frontend run build

check: test frontend

run:
	.venv/bin/uvicorn financial_interpreter.api.app:app --host 127.0.0.1 --port 8765

desktop:
	./packaging/build-macos.sh

hosted:
	./packaging/build-hosted.sh

container-check:
	./packaging/containers/check.sh
