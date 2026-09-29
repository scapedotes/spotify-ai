"""Read a Cloud Run service description and emit its environment two ways.

    gcloud run services describe <svc> --format=json | extract_service_env.py --env-file <path>
    gcloud run services describe <svc> --format=json | extract_service_env.py --secrets

``--env-file`` writes a YAML file for ``gcloud --env-vars-file``; ``--secrets``
prints ``KEY=SECRET:VERSION`` pairs for ``--set-secrets``, comma separated because
that is how gcloud's Cloud Run flags separate them (a semicolon makes the whole
spec one invalid value).

Used by ``deploy/gcp/jobs.sh`` so a Cloud Run Job runs with exactly the
environment its service does, without anyone copying secret names by hand.
"""

import argparse
import json
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--env-file", help="write plain env vars as YAML here")
    group.add_argument("--secrets", action="store_true", help="print secret refs")
    args = parser.parse_args()

    container = json.load(sys.stdin)["spec"]["template"]["spec"]["containers"][0]
    plain: list[tuple[str, str]] = []
    secrets: list[str] = []
    for entry in container.get("env", []):
        if "value" in entry and entry["value"] != "":
            plain.append((entry["name"], entry["value"]))
        elif "valueFrom" in entry:
            ref = entry["valueFrom"].get("secretKeyRef", {})
            secrets.append(
                f"{entry['name']}={ref.get('name')}:{ref.get('key', 'latest')}"
            )

    if args.secrets:
        sys.stdout.write(",".join(secrets))
    else:
        with open(args.env_file, "w") as handle:
            for name, value in plain:
                handle.write(f'{name}: "{value}"\n')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
