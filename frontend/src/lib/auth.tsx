import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";

import { ApiError, authApi, onSessionChange, refreshSession, setAccessToken, type Schemas, type User } from "./api";
import { useTheme, type Theme } from "./theme";

type AuthStatus = "loading" | "signed-in" | "signed-out";

type AuthContextValue = {
  status: AuthStatus;
  user: User | null;
  /** Resolves with the signed-in user, so the caller can route staff to the console. */
  login: (email: string, password: string, code?: string) => Promise<User>;
  register: (fullName: string, email: string, password: string, acceptTerms: boolean) => Promise<void>;
  /** Continue as the person the API has just signed in (a new login made from an invitation). */
  adopt: (session: Schemas["AuthResponse"]) => void;
  logout: () => Promise<void>;
  /** Apply a theme now and save it to the account, so it comes back on the next login. */
  setThemePreference: (theme: Theme) => void;
  /** "Email me about approvals": saved to the account. */
  setEmailNotifications: (on: boolean) => Promise<void>;
  setFullName: (name: string) => Promise<void>;
  /** Signs out every other device; this one continues with the session it gets back. */
  changePassword: (current: string, next: string) => Promise<void>;
};

/** Messages to this app in the browser's other tabs. */
const otherTabs = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel("omnipost-session");

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [user, setUser] = useState<User | null>(null);
  const { setTheme } = useTheme();
  // Saves run one after another so rapid clicks can't land out of order.
  const saveChain = useRef<Promise<unknown>>(Promise.resolve());

  /** Every way of signing in ends here: remember the user, restore their theme. */
  const signIn = useCallback(
    (u: User) => {
      setUser(u);
      setTheme(u.theme_preference);
      setStatus("signed-in");
      otherTabs?.postMessage({ signedIn: u.id });
    },
    [setTheme],
  );

  // On page load the access token is gone (memory only). If the refresh
  // cookie is still valid, silently start a new session.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const ok = await refreshSession();
      if (cancelled) return;
      if (!ok) {
        setStatus("signed-out");
        return;
      }
      try {
        const me = await authApi.me();
        if (!cancelled) signIn(me);
      } catch {
        if (!cancelled) setStatus("signed-out");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [signIn]);

  // A failed refresh anywhere in the app ends the session here.
  useEffect(
    () =>
      onSessionChange((signedIn) => {
        if (!signedIn) {
          setUser(null);
          setStatus("signed-out");
          queryClient.clear();
        }
      }),
    [queryClient],
  );

  // All tabs share one sign-in cookie. Signed out in one: signed out in all.
  // Somebody else signed in: start afresh, or this tab would act in their name
  // while still showing the first person's data.
  useEffect(() => {
    if (!otherTabs) return;
    const heard = (e: MessageEvent<{ signedIn: string | null }>) => {
      if (e.data.signedIn === null) setAccessToken(null);
      else if (user && user.id !== e.data.signedIn) window.location.reload();
    };
    otherTabs.addEventListener("message", heard);
    return () => otherTabs.removeEventListener("message", heard);
  }, [user]);

  const login = useCallback(async (email: string, password: string, code?: string) => {
    const res = await authApi.login(email, password, code);
    setAccessToken(res.access_token);
    signIn(res.user);
    return res.user;
  }, [signIn]);

  const register = useCallback(async (fullName: string, email: string, password: string, acceptTerms: boolean) => {
    const res = await authApi.register(fullName, email, password, acceptTerms);
    setAccessToken(res.access_token);
    signIn(res.user);
  }, [signIn]);

  const adopt = useCallback((session: Schemas["AuthResponse"]) => {
    setAccessToken(session.access_token);
    signIn(session.user);
  }, [signIn]);

  const logout = useCallback(async () => {
    try {
      await authApi.logout();
    } catch (e) {
      // Offline, or the server is down: the sign-in cookie still works, so don't
      // show a sign-in page as if they were out. (A refusal means there is no session left.)
      if (!(e instanceof ApiError) || e.status === 0 || e.status >= 500) {
        toast.error("You are still signed in: the server can’t be reached. Try again in a moment.");
        return;
      }
    }
    setAccessToken(null);
    otherTabs?.postMessage({ signedIn: null });
  }, []);

  const setThemePreference = useCallback(
    (next: Theme) => {
      setTheme(next); // instant on screen; the save happens in the background
      setUser((u) => (u ? { ...u, theme_preference: next } : u));
      saveChain.current = saveChain.current
        .then(() => authApi.updateMe({ theme_preference: next }))
        .catch(() => toast.error("Couldn’t save your theme to your account. It will still apply on this device."));
    },
    [setTheme],
  );

  const setEmailNotifications = useCallback(async (on: boolean) => {
    const updated = await authApi.updateMe({ email_notifications: on });
    setUser((u) => (u ? { ...u, email_notifications: updated.email_notifications } : u));
  }, []);

  const setFullName = useCallback(async (name: string) => {
    const updated = await authApi.updateMe({ full_name: name });
    setUser((u) => (u ? { ...u, full_name: updated.full_name } : u));
  }, []);

  const changePassword = useCallback(async (current: string, next: string) => {
    const session = await authApi.changePassword(current, next);
    setAccessToken(session.access_token); // the old one stopped working
  }, []);

  const value = useMemo(
    () => ({ status, user, login, register, adopt, logout, setThemePreference, setEmailNotifications, setFullName, changePassword }),
    [status, user, login, register, adopt, logout, setThemePreference, setEmailNotifications, setFullName, changePassword],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}
