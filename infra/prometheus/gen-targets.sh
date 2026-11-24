#!/usr/bin/env bash
set -euo pipefail
INFRA="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHONPATH="$INFRA" "${PYTHON:-python3}" -m agri_infra.promsd "$@"
PYTHONPATH="$INFRA" exec "${PYTHON:-python3}" -m agri_infra.panelsd "$@"
