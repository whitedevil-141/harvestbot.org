"use client";

import React from "react";
import { PageHeader, Panel, KeyValueList } from "../ui";
import { useAdminSession } from "../session";
import { PasswordPanel } from "./PasswordPanel";
import { SessionsPanel } from "./SessionsPanel";
import { TwoFactorPanel } from "./TwoFactorPanel";

export function SettingsScreen() {
  const { user } = useAdminSession();
  return (
    <>
      <PageHeader title="Security" description="Your sign-in, two-factor and the devices signed in to this account." />
      {user && (
        <Panel title="Account">
          <KeyValueList
            items={[
              ["Email", user.email],
              ["Two-factor", user.totp_enabled ? "On" : "Off"],
            ]}
          />
        </Panel>
      )}
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-2">
        <PasswordPanel />
        <TwoFactorPanel />
      </div>
      <SessionsPanel />
    </>
  );
}
