"use client";

import React, { useEffect, useState } from 'react';
import { Lock, User, Mail, Loader2, Eye, EyeOff, Sparkles } from 'lucide-react';
import { useAuth } from '@/context/AuthContext';
import { getApiUrl } from '@/lib/api';
import { nextParamFromLocation } from '@/lib/auth-redirect';
import { withViewTransition } from '@/src/lib/useViewTransition';
import { useRouter } from 'next/navigation';
import Reveal from '@/src/components/Reveal';
import ZzzLogo from '@/src/components/ZzzLogo';

export default function AuthPage() {
  const [isLoginMode, setIsLoginMode] = useState(true);
  const [formData, setFormData] = useState({ username: '', email: '', password: '' });
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  // Where the dashboard guard sent this visitor from (see app/dashboard/layout.tsx
  // and the open-redirect rule in lib/auth-redirect.ts). Already validated, and
  // already null when there is nothing to return to or the value was not a
  // same-origin path - so a `next` handed to the router by hand can never be one.
  // Read in an effect rather than during render: the value lives in the URL, and
  // this component is prerendered where there is no window.
  const [nextPath, setNextPath] = useState<string | null>(null);

  useEffect(() => {
    setNextPath(nextParamFromLocation());
  }, []);

  const { login } = useAuth();
  const router = useRouter();

  const handleAuth = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsLoading(true);
    setError('');
    setSuccess(false);

    try {
      const apiUrl = getApiUrl();
      const endpoint = isLoginMode ? '/auth/login' : '/auth/signup';
      const response = await fetch(`${apiUrl}${endpoint}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(formData),
      });

      if (!response.ok) {
        const data = await response.json();
        if (Array.isArray(data.detail)) {
          throw new Error(data.detail[0].msg || 'Validation failed');
        }
        throw new Error(data.detail || (isLoginMode ? 'Login failed' : 'Signup failed'));
      }

      const data = await response.json();

      if (isLoginMode) {
        login(data.access_token, data.user);
        // AuthContext.login() navigates to /dashboard itself, which is the right
        // default and is left alone. When the dashboard guard bounced this
        // visitor here, steer them on to the page they were originally headed for
        // instead of stopping at the overview.
        if (nextPath) withViewTransition(() => router.replace(nextPath));
      } else {
        // Sign-up returns no token (the backend hands back a user id only), so
        // there is nothing to authenticate with yet and no session to redirect
        // INTO: sending them at a guarded /dashboard/* path would bounce them
        // straight back here. `nextPath` survives the trip through the success
        // panel below, so the sign-in that follows lands them where they meant to
        // go - and the panel says so, rather than quietly dropping the promise.
        setSuccess(true);
      }
    } catch (err: any) {
      setError(err.message);
    } finally {
      setIsLoading(false);
    }
  };

  const switchMode = (mode: boolean) => {
    setIsLoginMode(mode);
    setError('');
    setSuccess(false);
  };

  return (
    <div className="min-h-screen flex items-center justify-center p-4 sm:p-6 relative">
      <div className="z-10 w-full max-w-md space-y-6">
        <div className="text-center space-y-3">
          <div className="flex justify-center mb-2">
            <ZzzLogo size={72} />
          </div>
          <h1 className="font-pixel font-bold text-3xl sm:text-4xl text-px-sm">
            {isLoginMode ? (
              <>Welcome <span className="text-eepy-blush">Back</span></>
            ) : (
              <>Sync your <span className="text-eepy-amber">Vibe</span></>
            )}
          </h1>
          <p className="text-ink-faint font-body text-sm">
            {isLoginMode
              ? 'Enter your credentials to wake up.'
              : 'Ready to connect your models to the world?'}
          </p>
        </div>

        {success ? (
          /* The success panel swap is a state reveal (200ms); going back to
             the form is an unmount, which is instant. */
          <Reveal className="panel pixel-caps p-6 sm:p-8 space-y-6 text-center [--cap:theme('colors.eepy.sage')]">
            <div className="flex justify-center mb-2">
              <div className="well p-4 text-eepy-sage">
                <Sparkles size={32} />
              </div>
            </div>
            <h2 className="font-pixel font-bold text-2xl text-ink">Vibe Synced!</h2>
            <p className="text-ink-faint text-sm">
              Your account has been tucked safely into the night.
            </p>
            {nextPath && (
              <p className="text-ink-dim text-xs font-body break-all">
                Sign in and we will take you straight to {nextPath}.
              </p>
            )}
            <button
              onClick={() => { setSuccess(false); setIsLoginMode(true); }}
              className="btn btn-sage w-full py-3"
            >
              Proceed to Login
            </button>
          </Reveal>
        ) : (
          <div className="panel pixel-caps p-5 sm:p-8 [--cap:theme('colors.eepy.pink')]">
            {/* Mode tabs — game-menu style */}
            <div className="well p-1.5 flex gap-1.5 mb-6">
              <button
                type="button"
                onClick={() => switchMode(true)}
                className={`flex-1 py-2 font-pixel font-bold text-sm ${
                  isLoginMode ? 'bg-eepy-blush text-night-deep shadow-pixel-sm' : 'text-ink-faint hover:text-ink'
                }`}
              >
                Log In
              </button>
              <button
                type="button"
                onClick={() => switchMode(false)}
                className={`flex-1 py-2 font-pixel font-bold text-sm ${
                  !isLoginMode ? 'bg-eepy-amber text-night-deep shadow-pixel-sm' : 'text-ink-faint hover:text-ink'
                }`}
              >
                Sign Up
              </button>
            </div>

            {error && (
              <div className="mb-5 p-3 bg-eepy-ember/10 border-2 border-eepy-ember/50 text-eepy-ember text-sm text-center font-body">
                {error}
              </div>
            )}

            <form onSubmit={handleAuth} className="space-y-5">
              <div className="space-y-4">
                {!isLoginMode && (
                  <div className="relative">
                    <User size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim" />
                    <input
                      type="text"
                      placeholder="Username"
                      required
                      className="input-pixel pl-9"
                      onChange={(e) => setFormData({ ...formData, username: e.target.value })}
                    />
                  </div>
                )}
                {!isLoginMode && (
                  <div className="relative">
                    <Mail size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim" />
                    <input
                      type="email"
                      placeholder="Email Address"
                      required
                      className="input-pixel pl-9"
                      onChange={(e) => setFormData({ ...formData, email: e.target.value })}
                    />
                  </div>
                )}
                {isLoginMode && (
                  <div className="relative">
                    <User size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim" />
                    <input
                      type="text"
                      placeholder="Username or email"
                      required
                      className="input-pixel pl-9"
                      onChange={(e) => setFormData({ ...formData, username: e.target.value })}
                    />
                  </div>
                )}
                <div className="relative">
                  <Lock size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim" />
                  <input
                    type={showPassword ? 'text' : 'password'}
                    placeholder="Password"
                    required
                    className="input-pixel pl-9 pr-11"
                    onChange={(e) => setFormData({ ...formData, password: e.target.value })}
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword(!showPassword)}
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-ink-dim hover:text-eepy-blush"
                    aria-label={showPassword ? 'Hide password' : 'Show password'}
                  >
                    {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                  </button>
                </div>
              </div>

              <button
                disabled={isLoading}
                className={`btn w-full py-3 text-base ${isLoginMode ? 'btn-blush' : 'btn-amber'}`}
              >
                {isLoading ? (
                  <Loader2 className="animate-spin" size={18} />
                ) : isLoginMode ? (
                  'Wake Up'
                ) : (
                  'Sync the Vibe'
                )}
              </button>
            </form>

            <div className="text-center text-sm text-ink-dim font-body mt-5">
              {isLoginMode ? "Don't have an account? " : 'Already have an account? '}
              <button
                type="button"
                onClick={() => switchMode(!isLoginMode)}
                className={`font-bold hover:underline ${isLoginMode ? 'text-eepy-blush' : 'text-eepy-amber'}`}
              >
                {isLoginMode ? 'Create one' : 'Log in'}
              </button>
            </div>
          </div>
        )}

        <p className="text-center text-ink-dim font-console text-[15px]">
          A quiet little server room, just for you.
        </p>
      </div>
    </div>
  );
}
