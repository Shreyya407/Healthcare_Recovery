import { Amplify } from "aws-amplify";
import { fetchAuthSession, getCurrentUser, signIn, signOut } from "aws-amplify/auth";
import { COGNITO, COGNITO_READY } from "./config";

let configured = false;

export function ensureAmplifyConfigured(): void {
  if (configured || !COGNITO_READY) return;
  Amplify.configure({
    Auth: {
      Cognito: {
        userPoolId: COGNITO.userPoolId,
        userPoolClientId: COGNITO.clientId,
      },
    },
  });
  configured = true;
}

export interface OperatorSession {
  username: string;
  token: string | null;
}

export async function currentSession(): Promise<OperatorSession | null> {
  if (!COGNITO_READY) return null;
  ensureAmplifyConfigured();
  try {
    const user = await getCurrentUser();
    const session = await fetchAuthSession();
    const token =
      session.tokens?.idToken?.toString() ?? session.tokens?.accessToken?.toString() ?? null;
    return { username: user.signInDetails?.loginId ?? user.username, token };
  } catch {
    return null;
  }
}

export async function signInWithCognito(
  username: string,
  password: string,
): Promise<{ done: boolean; nextStep?: string }> {
  ensureAmplifyConfigured();
  const result = await signIn({ username, password });
  const step = result.nextStep?.signInStep;
  if (step && step !== "DONE") return { done: false, nextStep: step };
  return { done: true };
}

export async function signOutCognito(): Promise<void> {
  await signOut();
}
