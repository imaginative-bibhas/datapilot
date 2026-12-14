# Runbook: S3 Access Denied (403)

## Symptoms
- `AccessDeniedException` or `AmazonS3Exception: Access Denied (Status Code: 403)` while reading
  landing or lake paths.
- Usually all files for the source fail, not just some.

## Common causes
1. A recent change to the IAM policy attached to the Glue job role (`shopnova-glue-ingest-role`).
2. An S3 bucket policy change on the landing bucket.
3. The KMS key policy no longer allows the role to decrypt (error then mentions KMS).
4. The source team moved files to a new prefix not covered by the policy.

## Diagnosis
1. The job log prints the assumed role and the policy version with its update time. A policy updated in
   the last 24 hours is the first suspect.
2. In CloudTrail, find `PutRolePolicy`, `CreatePolicyVersion` or `PutBucketPolicy` events in the last 24 hours.
3. Use IAM Policy Simulator with the role and the exact S3 path from the error.

## Fix
- **Do not** change IAM policies yourself. Raise a P1 or P2 to the Cloud Platform team with the role ARN,
  the S3 path, the request ID from the error, and the suspected policy version.
- After the policy is restored, rerun the failed job for the same run_date, then the downstream jobs.

## Prevention
IAM changes for data roles go through infrastructure code with a review from Data Platform.

## Owner
Cloud Platform team (#cloud-platform) owns IAM; Data Ingestion team owns the rerun.
