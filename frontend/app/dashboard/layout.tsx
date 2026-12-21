"use client";

import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useAuth } from '@/context/AuthContext';
import { usePathname, useRouter } from 'next/navigation';
import { authUrlFor, currentPathWithQuery, hasStoredSession } from '@/lib/auth-redirect';
import { LogOut, LayoutDashboard, Server, Library, UserCircle, Settings, Building2, Terminal, Activity, Menu, X, Lightbulb } from 'lucide-react';
import AnimatedLink from '@/src/components/AnimatedLink';
import ZzzLogo from '@/src/components/ZzzLogo';

export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  const { user, logout } = useAuth();
  const router = useRouter();
  const pathname = usePathname();
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  // 'checking' -> the guard has not decided yet, 'ready' -> there is a session,
  // 'redirecting' -> no session, the trip to the auth screen is in flight.
  const [session, setSession] = useState<'checking' | 'ready' | 'redirecting'>('checking');

  // Close the mobile drawer whenever the route changes.
  useEffect(() => {
    setMobileNavOpen(false);
  }, [pathname]);

  // The shell below is pinned to the viewport (h-screen), so <main> is the
  // only scroll container on a dashboard page. <main> persists across
  // client navigations, and the browser never resets a scroll container's
  // offset when its children swap - without this, a deep scroll on one page
  // would land the next page mid-scroll (the view-transition enter snapshot
  // would capture the mid-scroll state, reading as a broken refresh).
  // Layout effect: runs before paint, so every route - and the transition
  // snapshot taken off it - starts at the top.
  const mainRef = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    if (mainRef.current) mainRef.current.scrollTop = 0;
  }, [pathname]);

  // Prevent background scroll while the drawer is open.
  useEffect(() => {
    if (typeof document === 'undefined') return;
    document.body.style.overflow = mobileNavOpen ? 'hidden' : '';
    return () => { document.body.style.overflow = ''; };
  }, [mobileNavOpen]);

  // ---- Auth guard ---------------------------------------------------------
  // Every /dashboard/* page is client-rendered and reads the session out of
  // localStorage (context/AuthContext.tsx). A visitor with no token used to be
  // left on the "Loading cozy space..." panel forever: nothing decided they were
  // signed out, so nothing sent them anywhere. This is the one place that
  // decides, so it covers every dashboard route - the MCP library cards included
  // - with no per-page wiring.
  //
  // It reads localStorage rather than `user` on purpose: child effects run before
  // the AuthProvider's own effect in the same commit, so `user` is still null on
  // the first mount even for a signed-in visitor. Storage is the source of truth
  // both of them read.
  //
  // Mount only: the layout stays mounted across client-side navigation between
  // dashboard pages, and a session cannot change under a mounted shell except by
  // logging out, which navigates away from /dashboard.
  useEffect(() => {
    if (hasStoredSession()) {
      setSession('ready');
      return;
    }
    // Signed out, or a session too broken to draw: go to the auth screen carrying
    // this exact path + query, so signing in lands the visitor back here.
    setSession('redirecting');
    router.replace(authUrlFor(currentPathWithQuery()));
  }, [router]);

  // While the guard decides - one commit, and then either the shell below draws
  // or the redirect lands - say plainly what is happening. Nothing here spins and
  // nothing here waits forever, which is the difference from the panel it
  // replaces: that one was a terminal state, this one is never reached without a
  // decision being made in the same effect flush.
  if (session !== 'ready' || !user) {
    return (
      <div className="min-h-screen flex flex-col items-center justify-center gap-5">
        <ZzzLogo size={72} className="animate-twinkle" />
        <p className="font-pixel font-bold text-ink-faint text-px-sm">
          {session === 'redirecting' ? 'Taking you to sign in...' : 'Checking your session...'}
        </p>
      </div>
    );
  }

  const navItems = [
    { icon: <LayoutDashboard size={18} />, label: 'Overview', path: '/dashboard' },
    { icon: <Library size={18} />, label: 'MCP Library', path: '/dashboard/servers/library' },
    { icon: <Server size={18} />, label: 'My MCP Servers', path: '/dashboard/servers' },
    { icon: <Lightbulb size={18} />, label: 'Requests', path: '/dashboard/requests' },
    { icon: <UserCircle size={18} />, label: 'Account', path: '/dashboard/account' },
  ];

  // Superuser-only tabs: the Admin Panel (user directory + per-user usage
  // history) + the backend Debug Log console (streams the full backend log —
  // never visible to regular users).
  if (user.role === 'superuser') {
    navItems.push(
      {
        icon: <Terminal size={18} />,
        label: 'Debug Log',
        path: '/dashboard/debug',
      },
      {
        icon: <Building2 size={18} />,
        label: 'Admin Panel',
        path: '/dashboard/organization',
      },
      {
        icon: <Activity size={18} />,
        label: 'System Usage',
        path: '/dashboard/system-usage',
      },
      {
        icon: <Settings size={18} />,
        label: 'System Settings',
        path: '/dashboard/settings',
      },
    );
  }

  const navLinks = navItems.map((item) => {
    // Exact match only. Prefix matching made 'Overview' (=/dashboard) stay
    // highlighted on every /dashboard/* sub-page.
    const isActive = pathname === item.path;
    return (
      <AnimatedLink key={item.label} href={item.path}>
        <div
          className={`w-full flex items-center gap-3 px-3 py-2.5 font-pixel font-bold text-sm border-2 ${
            isActive
              ? 'bg-eepy-blush border-eepy-pink text-night-deep shadow-pixel-sm'
              : 'border-transparent text-ink-soft hover:text-ink hover:bg-night-raise hover:border-night-border'
          }`}
        >
          {item.icon} {item.label}
        </div>
      </AnimatedLink>
    );
  });

  const logo = (
    <div className="flex items-center gap-3 px-1 mb-6">
      <ZzzLogo size={36} />
      <span className="font-pixel font-bold text-xl tracking-tight text-ink text-px-sm">
        Eepy <span className="text-eepy-blush">Host</span>
      </span>
    </div>
  );

  const logoutButton = (
    <button
      onClick={logout}
      className="btn btn-danger w-full py-2.5 text-sm"
    >
      <LogOut size={16} /> Logout
    </button>
  );

  return (
    // Viewport-pinned shell: h-screen (NOT min-h-screen) keeps the row at
    // exactly the viewport height so <main> scrolls internally. min-h-screen
    // let long pages (the library) stretch the row to full content height,
    // the WINDOW then scrolled, and the sidebar - a flex child stretched to
    // content height with its items only at the top - scrolled away, leaving
    // a blank column and an unreachable nav mid-page.
    <div className="h-screen flex overflow-hidden">
      {/* Sidebar - desktop only */}
      <aside className="hidden md:block w-64 bg-night-surface border-r-2 border-night-border flex flex-col p-4 space-y-6 shrink-0">
        {logo}
        <nav className="flex-1 space-y-2">{navLinks}</nav>
        <div className="pt-4 border-t-2 border-night-line">{logoutButton}</div>
      </aside>

      {/* Mobile top bar */}
      <div className="md:hidden fixed top-0 inset-x-0 z-40 bg-night-surface/95 backdrop-blur-md border-b-2 border-night-border flex items-center justify-between px-4 h-14">
        <div className="flex items-center gap-2">
          <ZzzLogo size={30} />
          <span className="font-pixel font-bold text-lg tracking-tight text-ink">
            Eepy <span className="text-eepy-blush">Host</span>
          </span>
        </div>
        <button
          onClick={() => setMobileNavOpen(true)}
          className="btn-icon"
          aria-label="Open navigation menu"
        >
          <Menu size={20} />
        </button>
      </div>

      {/* Mobile drawer */}
      {mobileNavOpen && (
        <div className="md:hidden fixed inset-0 z-50">
          <div
            className="absolute inset-0 bg-night-deep/80 backdrop-blur-sm"
            onClick={() => setMobileNavOpen(false)}
          />
          <aside className="absolute left-0 top-0 bottom-0 w-72 max-w-[85vw] bg-night-surface border-r-2 border-night-border flex flex-col p-4 space-y-6">
            <div className="flex items-center justify-between">
              {logo}
              <button
                onClick={() => setMobileNavOpen(false)}
                className="btn-icon"
                aria-label="Close navigation menu"
              >
                <X size={18} />
              </button>
            </div>
            <nav className="flex-1 space-y-2 overflow-y-auto">{navLinks}</nav>
            <div className="border-t-2 border-night-line pt-4">{logoutButton}</div>
          </aside>
        </div>
      )}

      {/* Main Content Wrapper — the global starry backdrop shows through.
          The page's scroll container (the shell is viewport-pinned above). */}
      <main ref={mainRef} className="flex-1 overflow-y-auto relative min-w-0">
        <div className="p-4 sm:p-6 md:p-8 pt-20 md:pt-8">
          {children}
        </div>
      </main>
    </div>
  );
}
