const env = import.meta.env;

export type AuthMode = "cognito" | "local_demo";

export const AUTH_MODE: AuthMode =
  String(env.VITE_AUTH_MODE ?? "cognito").toLowerCase() === "local_demo"
    ? "local_demo"
    : "cognito";

export const API_BASE_URL = String(env.VITE_API_BASE_URL ?? "http://127.0.0.1:8000").replace(
  /\/$/,
  "",
);

export const COGNITO = {
  userPoolId: String(env.VITE_COGNITO_USER_POOL_ID ?? "").trim(),
  clientId: String(env.VITE_COGNITO_CLIENT_ID ?? "").trim(),
  region: String(env.VITE_COGNITO_REGION ?? "").trim(),
};

export const COGNITO_READY = Boolean(COGNITO.userPoolId && COGNITO.clientId && COGNITO.region);

export const SCOPE_LINE =
  "Synthetic data only | TRL 2 -> TRL 4 (RRL 3-4) | Lab validation | CI is test-only";
