"use client";

import React, { useState } from "react";
import { ApiError } from "@/lib/api";
import { auth } from "@/lib/admin/client";
import { useAdminResource } from "@/hooks/useAdminResource";
import { AsyncBlock, Badge, Button, Panel, Row, Rows, formatTimestamp, useToast } from "../ui";
import { useAdminSession } from "../session";

/** "Chrome on Windows" from a raw user agent, without a parsing library. */
const describeAgent = (agent: string | null): string => {
  if (!agent) return "Unknown device";
  const browser = /Edg\//.test(agent)
    ? "Edge"
    : /Firefox\//.test(agent)
      ? "Firefox"
      : /Chrome\//.test(agent)
        ? "Chrome"
        : /Safari\//.test(agent)
          ? "Safari"
          : "Browser";
  const os = /Windows/.test(agent)
    ? "Windows"
    : /Android/.test(agent)
      ? "Android"
      : /iPhone|iPad/.test(agent)
        ? "iOS"
        : /Mac OS X/.test(agent)
          ? "macOS"
          : /Linux/.test(agent)
            ? "Linux"
            : "";
  return os ? `${browser} on ${os}` : browser;
};

export function SessionsPanel() {
  const toast = useToast();
  const { logout } = useAdminSession();
  const { data, loading, error, refresh } = useAdminResource(() => auth.sessions(), []);
  const [busy, setBusy] = useState<string | null>(null);

  const revoke = async (id: string) => {
    setBusy(id);
    try {
      await auth.revokeSession(id);
      toast.success("Device signed out.");
      await refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Could not sign that device out.");
    } finally {
      setBusy(null);
    }
  };

  const signOutEverywhere = async () => {
    setBusy("all");
    try {
      await auth.logoutAll();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Could not sign out everywhere.");
      setBusy(null);
      return;
    }
    await logout(); // this device too
  };

  return (
    <Panel
      title="Signed-in devices"
      description="Revoke any you don't recognise."
      padded={false}
      actions={
        <Button size="sm" variant="danger" loading={busy === "all"} onClick={signOutEverywhere}>
          Sign out everywhere
        </Button>
      }
    >
      <AsyncBlock loading={loading && !data} error={error} onRetry={refresh} isEmpty={data?.length === 0}>
        <Rows>
          {data?.map((session) => (
            <Row key={session.id} className="items-center">
              <div className="min-w-0 flex-1">
                <p className="flex flex-wrap items-center gap-2 text-[13px] font-medium text-adm-text">
                  {describeAgent(session.user_agent)}
                  {session.current && <Badge tone="good">This device</Badge>}
                </p>
                <p className="mt-0.5 text-xs text-adm-mute">
                  {session.ip ?? "unknown address"} · active {formatTimestamp(session.last_seen_at)} · signed in{" "}
                  {formatTimestamp(session.created_at)}
                </p>
              </div>
              {!session.current && (
                <Button size="sm" loading={busy === session.id} onClick={() => revoke(session.id)}>
                  Sign out
                </Button>
              )}
            </Row>
          ))}
        </Rows>
      </AsyncBlock>
    </Panel>
  );
}
