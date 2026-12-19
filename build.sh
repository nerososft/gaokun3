#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  cat <<'EOF'
Usage:
  sudo ./build.sh rootfs ubuntu|debian|fedora|arch gnome|kde|minimal
  sudo ./build.sh image ubuntu|debian|fedora|arch gnome|kde|minimal

Optional environment variables:
  WORKDIR            Build output directory (default: ./out)
  CONTAINER_RUNTIME  Container CLI for Fedora rootfs (auto: docker or podman)
  TRANQUILOS_IMAGE   TranquilOS gaokun3-esp.img to merge into the image stage output
EOF
}

case "${1:-help}" in
  rootfs)
    [[ $# -eq 3 ]] || { usage >&2; exit 2; }
    exec bash "$REPO_DIR/scripts/02-rootfs.sh" "$2" "$3"
    ;;
  image)
    [[ $# -eq 3 ]] || { usage >&2; exit 2; }
    exec bash "$REPO_DIR/scripts/03-image.sh" "$2" "$3"
    ;;
  help|--help|-h)
    usage
    ;;
  *)
    echo "Unknown command: $1" >&2
    usage >&2
    exit 2
    ;;
esac
