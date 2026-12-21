import React from 'react';
import Link from 'next/link';
import Image from 'next/image';
import { KeyRound, Box, BarChart3 } from 'lucide-react';
import ZzzLogo from '../src/components/ZzzLogo';

// The current MCP server library (12-20: short labels pulled from the
// backend seed; the two Outlook and two Tactical RMM flavors share one
// label each). Re-pull the names from the seed when templates land.
const LIBRARY = [
  'Spotify', 'Zoho', 'Outlook', 'eBay Sell', 'Invoice Ninja', 'BookStack',
  'Ghost', 'Home Assistant', 'Immich', 'Google Analytics', 'X', 'Uber',
  'Uber Eats', 'Mercury', 'ElevenLabs', 'Cloudflare', 'Backblaze B2',
  'Atlassian', 'Microsoft Clarity', 'Remarkable', 'TrueNAS', 'Steam',
  'Portainer', 'Proxmox VE', 'Vaultwarden', 'Tactical RMM', 'HappyFox',
];

// The MCP clients Eepy Host is pointed at (official marks in
// /platform-icons, the same set the dashboard marquee uses).
const CLIENTS = [
  { name: 'Open WebUI', icon: '/platform-icons/open-webui.png' },
  { name: 'Google Gemini', icon: '/platform-icons/googlegemini.png' },
  { name: 'Claude Desktop', icon: '/platform-icons/anthropic.png' },
  { name: 'Cursor', icon: '/platform-icons/cursor.png' },
  { name: 'Opencode', icon: '/platform-icons/opencode.png' },
];

export default function LandingPage() {
  return (
    <div className="min-h-screen flex flex-col items-center p-6 relative overflow-hidden">
      {/* Top Navigation */}
      <nav className="w-full max-w-6xl flex items-center justify-between p-4 z-20">
        <div className="flex items-center gap-3">
          <ZzzLogo size={40} />
          <span className="font-pixel font-bold text-xl tracking-tight text-ink text-px-sm">
            Eepy <span className="text-eepy-blush">Host</span>
          </span>
        </div>
        <Link href="/auth">
          <button className="btn btn-ghost px-5 py-2 text-sm">Log In</button>
        </Link>
      </nav>

      <main className="z-10 text-center space-y-12 max-w-4xl flex-grow flex flex-col justify-center py-12 w-full">
        {/* Hero mascot — the logo carries the wordmark, so it stands alone: no box, no heading */}
        <div className="flex justify-center mb-2">
          <div className="relative inline-block">
            <img
              src="/eepy-chan.png"
              alt="Eepy-chan"
              width={448}
              height={410}
              style={{ imageRendering: 'pixelated' }}
            />
            <span className="absolute -right-7 top-4 font-pixel font-bold text-eepy-lilac text-lg animate-float-z">z</span>
            <span className="absolute -right-12 top-0 font-pixel font-bold text-eepy-lilac/80 text-xl animate-float-z" style={{ animationDelay: '0.9s' }}>z</span>
            <span className="absolute -right-16 top-[-14px] font-pixel font-bold text-eepy-lilac/60 text-2xl animate-float-z" style={{ animationDelay: '1.8s' }}>z</span>
          </div>
        </div>

        <div className="space-y-4">
          <h1 className="font-pixel font-bold text-2xl sm:text-3xl text-ink max-w-2xl mx-auto leading-relaxed text-px-sm">
            Your AI, connected to the <span className="text-eepy-pink">services you already use</span>
          </h1>
          <p className="text-ink-soft text-base sm:text-lg max-w-2xl mx-auto leading-relaxed">
            Eepy Host is a hosted MCP gateway. Pick a server from the library, plug in your own
            credentials, and point your AI client at it. One URL and one key per connection.
          </p>
        </div>

        <div className="flex gap-4 justify-center pt-2 flex-wrap">
          <Link href="/auth">
            <button className="btn btn-blush px-10 py-3.5 text-base shadow-glow-blush">Get Started</button>
          </Link>
          <Link href="/auth">
            <button className="btn btn-ghost px-8 py-3.5 text-base">Log In</button>
          </Link>
        </div>

        {/* How it works — the three literal steps of the product */}
        <div className="mt-8 sm:mt-12 panel pixel-caps p-6 sm:p-8 max-w-2xl mx-auto text-left space-y-5 [--cap:theme('colors.eepy.lilac')]">
          <h2 className="font-pixel font-bold text-xl sm:text-2xl text-ink">
            From the library to your AI in three steps
          </h2>
          {[
            {
              n: '1',
              title: 'Pick a server',
              desc: 'A growing library of pre-configured MCP servers, each one wired and tested before it lands. The row below is what is in it today.',
            },
            {
              n: '2',
              title: 'Add your own credentials',
              desc: 'Every connection runs on your own keys and logins, encrypted at rest. Each one also gets its own Eepy API key, so a client only ever sees the servers you connected it to.',
            },
            {
              n: '3',
              title: 'Point your AI at it',
              desc: 'Copy the URL and key into Open WebUI, Gemini, Claude Desktop, Cursor, or opencode. OAuth-capable clients like Gemini connect with the URL alone.',
            },
          ].map((step) => (
            <div key={step.n} className="flex gap-4">
              <span className="font-pixel font-bold text-lg text-eepy-sage shrink-0">{step.n}.</span>
              <div>
                <h3 className="font-body font-bold text-ink">{step.title}</h3>
                <p className="text-ink-faint text-sm leading-relaxed mt-1">{step.desc}</p>
              </div>
            </div>
          ))}
        </div>

        {/* The library, named */}
        <div className="max-w-2xl mx-auto">
          <p className="font-pixel font-bold text-sm text-ink mb-4">In the library today</p>
          <div className="flex flex-wrap justify-center gap-2">
            {LIBRARY.map((name) => (
              <span key={name} className="chip">{name}</span>
            ))}
          </div>
        </div>

        {/* The clients */}
        <div className="max-w-2xl mx-auto">
          <p className="font-pixel font-bold text-sm text-ink mb-4">Point it at the clients you already run</p>
          <div className="flex justify-center items-center gap-5 flex-wrap">
            {CLIENTS.map((c) => (
              <Image key={c.name} src={c.icon} alt={c.name} width={40} height={40} />
            ))}
          </div>
          <p className="text-ink-dim text-sm font-body mt-4">
            ...or any other MCP client.
          </p>
        </div>

        {/* Feature cards — each one a property of the product, stated literally */}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 sm:gap-6 mt-8 sm:mt-12 pb-8 w-full max-w-4xl mx-auto">
          {[
            {
              icon: <KeyRound size={22} />,
              tint: 'text-eepy-amber',
              cap: "[--cap:theme('colors.eepy.amber')]",
              title: 'One key per connection',
              desc: 'Every MCP server gets its own Eepy API key. Rotate or revoke one without touching the rest, and hand each client only the access it needs.',
            },
            {
              icon: <Box size={22} />,
              tint: 'text-eepy-sage',
              cap: "[--cap:theme('colors.eepy.sage')]",
              title: 'Contained',
              desc: 'Your credentials are encrypted at rest, and every server runs in its own sidecar. One misbehaving integration cannot reach the others.',
            },
            {
              icon: <BarChart3 size={22} />,
              tint: 'text-eepy-blush',
              cap: "[--cap:theme('colors.eepy.pink')]",
              title: 'Usage you can read',
              desc: 'Calls, responses, and errors per server, 30-day totals up front, and the raw rows kept for a year or more.',
            },
          ].map((feature) => (
            <div key={feature.title} className={`panel pixel-caps lift p-6 text-left ${feature.cap}`}>
              <div className={`well inline-flex p-3 mb-4 ${feature.tint}`}>{feature.icon}</div>
              <h3 className="font-pixel font-bold text-lg mb-2 text-ink">{feature.title}</h3>
              <p className="text-ink-faint text-sm leading-relaxed">{feature.desc}</p>
            </div>
          ))}
        </div>
      </main>

      <footer className="w-full py-8 text-center text-ink-dim font-console text-[15px]">
        &copy; 2026 Eepy Host &bull; Stay cozy.
      </footer>
    </div>
  );
}
