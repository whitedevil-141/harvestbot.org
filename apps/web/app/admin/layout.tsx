"use client";

import React from "react";
import { AdminShell } from "@/components/admin/AdminShell";
import { LoginCard } from "@/components/admin/LoginCard";
import { AdminSessionProvider, useAdminSession } from "@/components/admin/session";
import { Spinner, ToastProvider } from "@/components/admin/ui";

/**
 * Everything under /admin sits behind one session. The site is a static export,
 * so this gate is client side by necessity; the real enforcement is the API,
 * which answers 401 to every admin endpoint without a valid session. Hiding the
 * shell here is a courtesy, not the security boundary.
 */
function Gate({ children }: { children: React.ReactNode }) {
  const { status } = useAdminSession();

  if (status === "loading") {
    return (
      <div className="adm-root flex h-dvh items-center justify-center bg-adm-bg text-[13px] text-adm-mute">
        <Spinner className="mr-2 h-4 w-4" /> Checking session…
      </div>
    );
  }
  if (status === "out") {
    return (
      <div className="adm-root">
        <LoginCard />
      </div>
    );
  }
  return <AdminShell>{children}</AdminShell>;
}

export default function AdminLayout({ children }: { children: React.ReactNode }) {
  return (
    <AdminSessionProvider>
      <ToastProvider>
        <Gate>{children}</Gate>
      </ToastProvider>
    </AdminSessionProvider>
  );
}
