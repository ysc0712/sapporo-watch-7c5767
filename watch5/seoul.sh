#!/usr/bin/env bash
# Run once in Google Cloud Shell in a dedicated billing-enabled project.
set -euo pipefail
cd "$(dirname "$0")"
project=$(gcloud config get-value project)
test -n "$project" && test "$project" != "(unset)" || exit 1
region=asia-northeast3
bucket="$project-sapporo5"
account="sapporo5@$project.iam.gserviceaccount.com"
read -rp "Enable billable cloud resources in $project? Enter YES: " answer
[[ $answer == YES ]] || exit 1
gcloud services enable run.googleapis.com cloudscheduler.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com storage.googleapis.com iam.googleapis.com
gcloud iam service-accounts create sapporo5
gcloud storage buckets create "gs://$bucket" --location="$region" --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets add-iam-policy-binding "gs://$bucket" --member="serviceAccount:$account" --role=roles/storage.objectUser
secrets=""
add_secret(){
  local name="$1" value="$2" id="sapporo5-$1"
  printf %s "$value" | gcloud secrets create "$id" --replication-policy=automatic --data-file=-
  gcloud secrets add-iam-policy-binding "$id" --member="serviceAccount:$account" --role=roles/secretmanager.secretAccessor >/dev/null
  secrets="${secrets:+$secrets,}$name=$id:latest"
}
add_secret SAPPORO_KEY "$(openssl rand -base64 32)"
vars="SAPPORO_BUCKET=$bucket"
read -rp "Connect your Kakao app? [y/N] " connect
if [[ $connect == y ]]; then
  for name in KAKAO_REST_API_KEY KAKAO_CLIENT_SECRET KAKAO_REFRESH_TOKEN; do
    read -rsp "$name (Client Secret optional): " value; echo
    if [[ -n $value ]]; then add_secret "$name" "$value"; else [[ $name == KAKAO_CLIENT_SECRET ]] || exit 1; fi
  done
  vars="$vars,KAKAO_ON=true"
  read -rp "Automatically forward successful alerts by Gmail to one friend? [y/N] " mail
  if [[ $mail == y ]]; then
    for name in GMAIL_USER GMAIL_APP_PASSWORD FRIEND_EMAIL; do
      read -rsp "$name: " value; echo
      test -n "$value"
      if [[ $name == FRIEND_EMAIL ]]; then
        read -rsp "Repeat recipient: " repeated; echo
        test "$value" = "$repeated"
      fi
      add_secret "$name" "$value"
    done
    vars="$vars,MAIL_ON=true"
  fi
fi
stage=$(mktemp -d)
cp cloud.py store.py graph.cjs notify.py kakao.py Dockerfile "$stage/"
gcloud run jobs deploy sapporo5 --source="$stage" --region="$region" --service-account="$account" --set-env-vars="$vars" --set-secrets="$secrets" --memory=2Gi --cpu=1 --task-timeout=12m --max-retries=0 --tasks=1 --quiet
gcloud run jobs execute sapporo5 --region="$region" --wait
gcloud run jobs add-iam-policy-binding sapporo5 --region="$region" --member="serviceAccount:$account" --role=roles/run.invoker
gcloud scheduler jobs create http sapporo5 --location="$region" --schedule="17 * * 12,1 *" --time-zone=Asia/Seoul --uri="https://run.googleapis.com/v2/projects/$project/locations/$region/jobs/sapporo5:run" --http-method=POST --oauth-service-account-email="$account" --max-retry-attempts=0
