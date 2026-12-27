# Teardown After Review 1

> **DO NOT RUN BEFORE REVIEW 1 (9 January 2027).**
>
> Keep the Lane A stack `healthcare-recovery-lane-a-dev` and the demo resources up for the Review 1 demo and the rehearsals before it. Run these steps only after the review, after you save the evidence you need, and only with team approval.
>
> These commands delete cloud resources. They do not change Git history, branches, `main`, or committed files. All resources are for synthetic-data lab validation only (TRL 2 -> TRL 4, RRL 3-4).

## 1. Before you delete anything

- Confirm that Review 1 is over and that no rehearsal or demo still needs the stack.
- Save any evidence you need: redacted screenshots, smoke reports under `logs/`, and exported result files.
- Use the lab AWS account only. Use profile `default` and region `ap-south-1` as used in the lab setup.
- Never commit bucket names, account IDs, ARNs, `.env` files or `samconfig.toml` to the repository.

## 2. Lane A stack and S3 prefix cleanup

The Lane A stack `healthcare-recovery-lane-a-dev` stays up until the demo ends. To remove it after Review 1:

```bash
# Optional: list the bucket prefixes first (read-only).
aws s3 ls s3://<lane-a-bucket-name>/ --profile default --region ap-south-1

# Delete the stack. This removes the stack-managed resources:
# S3 buckets/objects, DynamoDB table, Step Functions state machine,
# Lambda functions and their CloudWatch log groups.
sam delete --stack-name healthcare-recovery-lane-a-dev --profile default --region ap-south-1
```

If you created any S3 prefixes or objects by hand outside the stack, empty and delete them after the stack delete. Use the S3 console or `aws s3 rm` with the exact prefix. Do not copy bucket names into the repository.

## 3. Temporary Amplify app and hosting (only if deployed)

The Amplify + Cognito web app is an optional branch (`feat/amplify-cognito-webapp`). Skip this section if no Amplify app exists.

1. Open the AWS Amplify console in `ap-south-1`.
2. Select the operator web app.
3. Delete each hosting branch/environment, then delete the Amplify app.
4. Remove any build settings, environment variables or domain links you added by hand.

## 4. Amazon Cognito User Pool and App Client (only if deployed)

1. Open the Amazon Cognito console in `ap-south-1`.
2. Open the User Pool used by the operator web app.
3. Delete the App Client (or confirm it is removed with the pool).
4. Delete the User Pool. This removes all test operator accounts.
5. Remove local copies of the pool ID and client ID from untracked `.env` files.

## 5. Temporary API or backend host (only if deployed)

- The local FastAPI service runs only on `127.0.0.1:8000`. Stop that process if it is still running.
- If you deployed the API to a cloud host (for example Lambda, App Runner or EC2), delete that host or service in the same region.
- If you added the API URL to Amplify environment variables, delete those values with the Amplify app.

## 6. Final checks

- Confirm the Lane A stack is gone:

```bash
aws cloudformation describe-stacks \
  --stack-name healthcare-recovery-lane-a-dev \
  --profile default --region ap-south-1
```

  It should report that the stack does not exist.

- Confirm no Amplify app or Cognito User Pool remains in `ap-south-1`.
- Keep `main` history as it is. Teardown does not change Git branches or commits.
