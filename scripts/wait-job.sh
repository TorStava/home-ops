#!/bin/sh
# wait-job.sh NAMESPACE JOB [TIMEOUT_SECONDS] [POLL_SECONDS]
# Waits until a Job is Complete or Failed. Exit 0 = complete, 1 = failed, 2 = timed out.
# (`kubectl wait --for=condition=complete` never returns for a failed Job.)
ns="$1"; job="$2"; timeout="${3:-1800}"; poll="${4:-10}"
case "$ns$job" in "") echo "usage: wait-job.sh NAMESPACE JOB [TIMEOUT] [POLL]" >&2; exit 64 ;; esac
end=$(( $(date +%s) + timeout ))
while :; do
  types="$(kubectl --namespace "$ns" get job "$job" --output=jsonpath='{range .status.conditions[?(@.status=="True")]}{.type} {end}' 2>/dev/null || true)"
  case " $types" in
    *" Failed "*) echo "job $job failed" >&2; exit 1 ;;
    *" Complete "*) exit 0 ;;
  esac
  if [ "$(date +%s)" -ge "$end" ]; then echo "job $job: timed out after ${timeout}s" >&2; exit 2; fi
  sleep "$poll"
done
