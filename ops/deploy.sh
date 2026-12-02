#!/usr/bin/env bash
# deploy.sh — push a tagged image to Gitea and roll it out in k3s.
#
# Usage (run on docker-host or any machine with docker + kubectl access):
#
#   ./ops/deploy.sh futbol-api <SHA> [MODE]
#   ./ops/deploy.sh futbol-web <SHA> [MODE]
#   ./ops/deploy.sh futbol-modelo <SHA> [MODE]    # updates every CronJob
#
# MODE (optional, default "all"):
#   all      build + push, then roll out. Needs docker AND kubectl on this machine
#            (the Mac has both; docker-host has no kubectl, the control-plane no docker).
#   build    build + push only (docker; run on docker-host).
#   rollout  roll out an image that is already pushed (kubectl only; run on the
#            control-plane or anywhere kubectl reaches the cluster). Does not check
#            that the tag exists in the registry: push it first.
#
# <SHA> is the short image digest you want to deploy (e.g. e9ad60d).
# The script builds the image, tags it :<SHA>, pushes to the Gitea
# registry, then updates the relevant k8s workloads and waits for
# rollout to complete.
#
# One-time prerequisites (see CLAUDE.md):
#   kubectl create secret docker-registry gitea-registry \
#     --docker-server=gitea.josephbernal.com \
#     --docker-username=joe \
#     --docker-password=<GITEA_TOKEN>
#   docker login gitea.josephbernal.com   # on docker-host
#
# IMPORTANT ORDERING when a CronJob's manifest itself also changed
# (new args, new schedule, a brand-new CronJob -- not just a new image):
# run `kubectl apply -f k8s/cronjobs.yaml` FIRST, then this script
# SECOND (or re-run this script's patch_cronjob calls if the image was
# already pushed). Real incident, 2026-09-30: running this script's
# patch_cronjob step, then `kubectl apply -f k8s/cronjobs.yaml`
# afterward to pick up an args change, silently reverted every
# CronJob's image back to whatever k8s/cronjobs.yaml hardcodes
# (:latest) -- `apply` does a full spec reconciliation, so it undoes
# an out-of-band `kubectl patch`'s SHA pin, not just the fields you
# meant to change. A Job spawned in the brief window between that
# `apply` and the next SHA re-patch gets permanently stuck on the
# stale spec (Job specs are immutable once created -- a later patch to
# the CronJob only affects future ticks, not that already-created Job),
# and fails until backoffLimit is exhausted. Harmless if it's a
# frequent job (the next tick just works), but don't assume `apply`
# is a no-op for image tracking just because you didn't touch the
# image line yourself.

set -euo pipefail

REGISTRY="gitea.josephbernal.com/joe"
USAGE="Usage: $0 <futbol-api|futbol-web|futbol-modelo> <sha> [all|build|rollout]"

TARGET="${1:-}"
SHA="${2:-}"
MODE="${3:-all}"

[[ -z "$TARGET" || -z "$SHA" ]] && { echo "$USAGE"; exit 1; }
case "$MODE" in
    all|build|rollout) ;;
    *) echo "Unknown mode: $MODE"; echo "$USAGE"; exit 1 ;;
esac

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

build_and_push() {
    local name="$1"
    local dockerfile="$2"
    local context="$3"

    if [[ "$MODE" == "rollout" ]]; then
        echo "==> Skipping build of $name (mode: rollout)"
        return 0
    fi
    echo "==> Building $name ..."
    # --platform linux/amd64 is required, not cosmetic: every real
    # workload (futbol-api, futbol-web, all 3 CronJobs) is nodeSelector-
    # pinned to k3s-control-plane, which is amd64 -- building on an
    # Apple Silicon Mac without this produces an arm64 image that pulls
    # fine but fails at container start with "exec format error" (a
    # real incident, 2026-09-14: silently masked for hours by an
    # unrelated DNS outage blocking the pull entirely, only surfaced
    # once that was fixed and the pull actually succeeded).
    docker build --provenance=false --platform linux/amd64 \
        -t "${REGISTRY}/${name}:${SHA}" \
        -t "${REGISTRY}/${name}:latest" \
        -f "${REPO_ROOT}/${dockerfile}" \
        "${REPO_ROOT}/${context}"

    echo "==> Pushing ${name}:${SHA} and :latest ..."
    docker push "${REGISTRY}/${name}:${SHA}"
    docker push "${REGISTRY}/${name}:latest"
}

rollout_deployment() {
    local deployment="$1"
    local container="$2"
    local image="$3"

    if [[ "$MODE" == "build" ]]; then
        echo "==> Skipping rollout of ${deployment} (mode: build)"
        return 0
    fi
    echo "==> Rolling out ${deployment} ..."
    kubectl set image "deployment/${deployment}" "${container}=${image}"
    kubectl rollout status "deployment/${deployment}" --timeout=120s
}

patch_cronjob() {
    local cronjob="$1"
    local container="$2"
    local image="$3"

    if [[ "$MODE" == "build" ]]; then
        return 0
    fi

    # A CronJob in this list that is not on the cluster yet (e.g. a league whose
    # launch is still pending) is skipped; any other kubectl failure aborts.
    local out
    if ! out=$(kubectl get cronjob "${cronjob}" 2>&1); then
        if grep -q "NotFound" <<<"$out"; then
            echo "==> Skipping CronJob ${cronjob}: not found on the cluster"
            return 0
        fi
        echo "$out" >&2
        return 1
    fi

    echo "==> Patching CronJob ${cronjob} ..."
    kubectl patch cronjob "${cronjob}" \
        -p "{\"spec\":{\"jobTemplate\":{\"spec\":{\"template\":{\"spec\":{\"containers\":[{\"name\":\"${container}\",\"image\":\"${image}\"}]}}}}}}"
}

case "$TARGET" in
    futbol-api)
        build_and_push "futbol-api" "Dockerfile.api" "."
        rollout_deployment "futbol-api" "futbol-api" "${REGISTRY}/futbol-api:${SHA}"
        ;;

    futbol-web)
        build_and_push "futbol-web" "web/Dockerfile" "web"
        rollout_deployment "futbol-web" "futbol-web" "${REGISTRY}/futbol-web:${SHA}"
        ;;

    futbol-modelo)
        build_and_push "futbol-modelo" "Dockerfile" "."
        patch_cronjob "futbol-nightly-refresh" "refresh"      "${REGISTRY}/futbol-modelo:${SHA}"
        patch_cronjob "futbol-auto-slate"      "auto-slate"   "${REGISTRY}/futbol-modelo:${SHA}"
        patch_cronjob "futbol-auto-grade"      "auto-grade"   "${REGISTRY}/futbol-modelo:${SHA}"
        # Found 2026-09-21: these two were missing from this list, so they
        # stayed on :latest with imagePullPolicy: IfNotPresent -- pushing a
        # new :latest silently did nothing for them once any image had ever
        # been cached under that tag on the node. Confirmed live: while the
        # three CronJobs above tracked the current SHA correctly, these two
        # were still sitting on a stale :latest days after a real deploy.
        patch_cronjob "futbol-odds-daily"      "odds-daily"   "${REGISTRY}/futbol-modelo:${SHA}"
        patch_cronjob "futbol-odds-intraday"   "odds-intraday" "${REGISTRY}/futbol-modelo:${SHA}"
        # Added with futbol-pipeline-health (k8s/cronjobs.yaml, 2026-09-22)
        # -- same stale-:latest trap the two odds CronJobs hit above.
        patch_cronjob "futbol-pipeline-health" "pipeline-health" "${REGISTRY}/futbol-modelo:${SHA}"
        # Added with futbol-props-final-pass (k8s/cronjobs.yaml, ADR-010,
        # 2026-09-29) -- adding it here on the SAME deploy that introduces
        # the CronJob, specifically to not repeat the stale-:latest trap
        # documented twice above.
        patch_cronjob "futbol-props-final-pass" "props-final-pass" "${REGISTRY}/futbol-modelo:${SHA}"
        # Added with futbol-nfl-injury-recheck (2026-12-02, ADR-022) -- same reason as above.
        patch_cronjob "futbol-nfl-injury-recheck" "nfl-injury-recheck" "${REGISTRY}/futbol-modelo:${SHA}"
        # Added with futbol-live-winprob (k8s/cronjobs.yaml, ADR-011,
        # 2026-09-30) -- same reason as the line above.
        patch_cronjob "futbol-live-winprob" "live-winprob" "${REGISTRY}/futbol-modelo:${SHA}"
        # Added with futbol-nightly-refresh-bundesliga (k8s/cronjobs.yaml,
        # phase 2 expansion, 2026-10) -- same stale-:latest trap as above.
        patch_cronjob "futbol-nightly-refresh-bundesliga" "refresh-bundesliga" "${REGISTRY}/futbol-modelo:${SHA}"
        ;;

    *)
        echo "Unknown target: $TARGET"
        echo "$USAGE"
        exit 1
        ;;
esac

echo ""
echo "Deploy complete (${MODE}): ${TARGET} -> ${REGISTRY}/${TARGET}:${SHA}"
