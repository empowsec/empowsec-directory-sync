# Google Cloud Run job + Cloud Scheduler (keyless)

Runs the container image on a schedule, signs the Google delegation token without a key file, and
reads the empowsec key from Secret Manager.

```bash
PROJECT=example-project
REGION=europe-west1
RUNTIME_SA=directory-sync-run@$PROJECT.iam.gserviceaccount.com     # the job's identity
DWD_SA=directory-sync@$PROJECT.iam.gserviceaccount.com             # has domain-wide delegation

gcloud services enable run.googleapis.com cloudscheduler.googleapis.com secretmanager.googleapis.com \
  admin.googleapis.com iamcredentials.googleapis.com artifactregistry.googleapis.com --project $PROJECT

# 1. The runtime identity may sign JWTs for the delegated service account (may be the same account).
gcloud iam service-accounts add-iam-policy-binding $DWD_SA --project $PROJECT \
  --member "serviceAccount:$RUNTIME_SA" --role roles/iam.serviceAccountTokenCreator

# 2. The empowsec key in Secret Manager, readable by the runtime identity.
printf '%s' "csk_..." | gcloud secrets create empowsec-api-key --data-file=- --project $PROJECT
gcloud secrets add-iam-policy-binding empowsec-api-key --project $PROJECT \
  --member "serviceAccount:$RUNTIME_SA" --role roles/secretmanager.secretAccessor

# 3. sync.yaml as a secret too (simple to mount; it holds no secrets itself).
gcloud secrets create directory-sync-config --data-file=sync.yaml --project $PROJECT

# 4. The image, built from the repository's Dockerfile and pushed to Artifact Registry.
gcloud builds submit --tag $REGION-docker.pkg.dev/$PROJECT/tools/empowsec-directory-sync:0.1.0 .

# 5. The job. Start with "plan"; later "apply", then add "--allow-removals".
gcloud run jobs create empowsec-directory-sync --project $PROJECT --region $REGION \
  --image $REGION-docker.pkg.dev/$PROJECT/tools/empowsec-directory-sync:0.1.0 \
  --service-account $RUNTIME_SA --max-retries 0 --task-timeout 3600 \
  --set-secrets EMPOWSEC_API_KEY=empowsec-api-key:latest,/config/sync.yaml=directory-sync-config:latest \
  --args plan

# 6. Daily at 05:15 UTC.
gcloud scheduler jobs create http empowsec-directory-sync --project $PROJECT --location $REGION \
  --schedule "15 5 * * *" --time-zone UTC \
  --uri "https://run.googleapis.com/v2/projects/$PROJECT/locations/$REGION/jobs/empowsec-directory-sync:run" \
  --http-method POST --oauth-service-account-email $RUNTIME_SA
```

The Cloud Scheduler call also needs the runtime identity (or another one you choose) to have
`roles/run.invoker` on the job. In `sync.yaml`:

```yaml
source:
  type: google
  google:
    admin_email: directory-sync-admin@example.com
    credentials: keyless
    service_account_email: directory-sync@example-project.iam.gserviceaccount.com
    groups: ["all-staff@example.com"]
sync:
  managed_domains: [example.com]
```

`--max-retries 0` keeps Cloud Run from repeating a run the tool already stopped on purpose (exit
code 5, safety rule). Exit codes appear in the job's execution logs; alert on failed executions.
