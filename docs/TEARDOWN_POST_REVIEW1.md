# Teardown After Review 1 (After 9 January 2027)

Short checklist to clean up cloud resources after the Review 1 demo. Run it only after the demo and after saving any evidence you need. These steps delete resources; they do not touch Git history or `main`.

All resources are for synthetic-data lab validation only (TRL 2 -> TRL 4, RRL 3-4).

## 1. AWS Amplify app and hosting environments

1. Open the AWS Amplify console in `ap-south-1`.
2. Select the operator web app.
3. Delete each hosting branch/environment, then delete the Amplify app.
4. Remove any Amplify build settings or domain links if you added them by hand.

## 2. Amazon Cognito User Pool and App Client

1. Open the Amazon Cognito console in `ap-south-1`.
2. Open the User Pool used by the operator web app.
3. Delete the App Client (or confirm it is removed with the pool).
4. Delete the User Pool. This removes all test operator accounts.
5. Remove local copies of the pool ID and client ID from untracked `.env` files.

## 3. API/backend host (if deployed)

- The local FastAPI service runs only on `127.0.0.1:8000`. Stop the process if it is still running.
- If you deployed the API to a cloud host (for example Lambda, App Runner or EC2), delete that host or service in the same region.
- If you added the API URL to Amplify environment variables, delete those values with the Amplify app.

## 4. Lane A stack and S3 prefix cleanup

The Lane A stack `healthcare-recovery-lane-a-dev` stays up until the demo ends. To remove it after Review 1:

```bash
# Optional: list the bucket prefixes first (read-only).
aws s3 ls s3://<lane-a-bucket-name>/ --profile default --region ap-south-1

# Delete the stack (this also removes stack-managed resources).
sam delete --stack-name healthcare-recovery-lane-a-dev --profile default --region ap-south-1
```

If you created any S3 prefixes or objects by hand outside the stack, empty and delete them after the stack delete. Never commit bucket names, account IDs or ARNs to the repository.

## 5. Final checks

- Confirm the Lane A stack is gone: `aws cloudformation describe-stacks --stack-name healthcare-recovery-lane-a-dev --profile default --region ap-south-1` should report it does not exist.
- Confirm no Amplify app or Cognito User Pool remains in `ap-south-1`.
- Keep `main` history as it is. Teardown does not change Git branches or commits.
