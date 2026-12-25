import type { ReactNode } from "react";

export default function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <div className="grid min-h-dvh lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
      <aside className="relative hidden overflow-hidden border-r border-rule bg-ink text-paper lg:block" aria-hidden>
        {/* a compass rose drawn as a chart would: bearings first, the needle on the one heading that matters */}
        <svg viewBox="0 0 600 800" className="absolute inset-0 h-full w-full" preserveAspectRatio="xMidYMid slice">
          <g fill="none" stroke="#7fb4f0" strokeOpacity="0.35">
            <circle cx="300" cy="420" r="250" />
            <circle cx="300" cy="420" r="190" strokeDasharray="2 10" />
            <circle cx="300" cy="420" r="120" />
            {Array.from({ length: 36 }).map((_, i) => {
              const a = (i * 10 * Math.PI) / 180;
              const r1 = i % 9 === 0 ? 215 : i % 3 === 0 ? 232 : 241;
              return <line key={i} x1={300 + Math.sin(a) * r1} y1={420 - Math.cos(a) * r1} x2={300 + Math.sin(a) * 250} y2={420 - Math.cos(a) * 250} />;
            })}
            <path d="M0 610 C150 560 240 640 380 590 S560 520 600 560" strokeOpacity="0.2" />
            <path d="M0 250 C120 280 260 210 400 250 S540 300 600 270" strokeOpacity="0.2" />
          </g>
          <path d="M300 420 L402 318" stroke="#f07db8" strokeWidth="3" strokeLinecap="round" />
          <path d="M402 318 l-34 8 l26 26 z" fill="#f07db8" />
          <circle cx="300" cy="420" r="6" fill="#f07db8" />
        </svg>
        <div className="relative flex h-full flex-col justify-between p-10">
          <p className="font-display text-2xl font-semibold tracking-tight">CareerPilot</p>
          <p className="max-w-sm font-display text-3xl leading-tight font-semibold">You hold the heading. Nothing is sent or submitted until you clear it.</p>
        </div>
      </aside>
      <main className="flex items-center justify-center px-5 py-10">
        <div className="w-full max-w-md">{children}</div>
      </main>
    </div>
  );
}
