"use client";

import React, { createContext, useContext, useState, useEffect } from 'react';
import { useRouter } from 'next/navigation';
import { withViewTransition } from '@/src/lib/useViewTransition';

interface AuthUser {
  username: string;
  role: string;
  email: string;
  fullName?: string;
}

interface AuthContextType {
  user: AuthUser | null;
  token: string | null;
  login: (token: string, user: AuthUser) => void;
  logout: () => void;
  isLoading: boolean;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const router = useRouter();

  useEffect(() => {
    const storedToken = localStorage.getItem('eepy_token');
    const storedUser = localStorage.getItem('eepy_user');

    if (storedToken && storedUser) {
      setToken(storedToken);
      setUser(JSON.parse(storedUser));
    }
    setIsLoading(false);
  }, []);

  const login = (newToken: string, newUser: AuthUser) => {
    localStorage.setItem('eepy_token', newToken);
    localStorage.setItem('eepy_user', JSON.stringify(newUser));
    setToken(newToken);
    setUser(newUser);
    // View-enter into the dashboard when the browser supports it (graceful
    // instant nav otherwise — see src/lib/useViewTransition.ts). The logout
    // push to '/' deliberately stays plain: the landing page has no named
    // content root, so there is nothing to animate out.
    withViewTransition(() => router.push('/dashboard'));
  };

  const logout = () => {
    localStorage.removeItem('eepy_token');
    localStorage.removeItem('eepy_user');
    setToken(null);
    setUser(null);
    router.push('/');
  };

  return (
    <AuthContext.Provider value={{ user, token, login, logout, isLoading }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
}
