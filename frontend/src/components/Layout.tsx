import { NavLink, Outlet } from "react-router-dom";
import { useAuth } from "../hooks/useAuth";

const NAV = [
  { to: "/chat", label: "Chat", hint: "Streaming agent console" },
  { to: "/agents", label: "Agents", hint: "Behaviour artifacts" },
  { to: "/kb", label: "Knowledge", hint: "Documents and retrieval" },
  { to: "/tools", label: "Tools", hint: "Registry, ACL, test calls" },
  { to: "/evals", label: "Evaluation", hint: "Datasets, runs, gates" },
  { to: "/traces", label: "Traces", hint: "Span trees and cost" },
  { to: "/behavior", label: "Behavior", hint: "Slots, canary, rollback" },
  { to: "/admin", label: "Admin", hint: "Tenant, audit, budgets" },
];

export default function Layout() {
  const { user, logout } = useAuth();
  return (
    <div className="flex min-h-full bg-slate-950 text-slate-100">
      <aside className="flex w-60 shrink-0 flex-col border-r border-slate-800 bg-slate-900/60">
        <div className="px-5 py-5">
          <div className="text-lg font-semibold">
            AgentForge <span className="text-slate-400">Console</span>
          </div>
          <p className="mt-1 text-xs text-slate-500">Behaviour is a deployable artifact.</p>
        </div>
        <nav className="flex-1 space-y-1 px-3">
          {NAV.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              className={({ isActive }) =>
                `block rounded-md px-3 py-2 text-sm transition ${
                  isActive
                    ? "bg-indigo-600/20 text-indigo-200"
                    : "text-slate-300 hover:bg-slate-800 hover:text-slate-100"
                }`
              }
            >
              <span className="font-medium">{item.label}</span>
              <span className="mt-0.5 block text-[11px] text-slate-500">{item.hint}</span>
            </NavLink>
          ))}
        </nav>
        <div className="border-t border-slate-800 px-4 py-4 text-xs">
          {user ? (
            <>
              <div className="truncate text-slate-300">{user.email}</div>
              <div className="mt-0.5 text-slate-500">
                {user.role} · tenant {user.tenant_id.slice(0, 8)}
              </div>
            </>
          ) : (
            <div className="text-slate-500">not signed in</div>
          )}
          <button
            type="button"
            onClick={logout}
            className="mt-3 text-slate-400 hover:text-rose-300"
          >
            Sign out
          </button>
        </div>
      </aside>
      <main className="min-w-0 flex-1 overflow-x-hidden">
        <Outlet />
      </main>
    </div>
  );
}