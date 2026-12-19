"use client";

import React, { useState } from "react";
import { ApiError } from "@/lib/api";
import { auth } from "@/lib/admin/client";
import { Alert, Button, Input, Panel, useToast } from "../ui";

export function PasswordPanel() {
  const toast = useToast();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const mismatch = confirm.length > 0 && next !== confirm;
  const valid = current.length > 0 && next.length >= 12 && next === confirm;

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!valid) return;
    setPending(true);
    setError(null);
    try {
      await auth.changePassword(current, next);
      setCurrent("");
      setNext("");
      setConfirm("");
      toast.success("Password changed. Other devices were signed out.");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not reach the API.");
    } finally {
      setPending(false);
    }
  };

  return (
    <Panel title="Password" description="Changing it signs out every other device.">
      <form onSubmit={submit} className="space-y-3">
        <Input
          label="Current password"
          type="password"
          autoComplete="current-password"
          value={current}
          onChange={(event) => setCurrent(event.target.value)}
        />
        <Input
          label="New password"
          type="password"
          autoComplete="new-password"
          hint="At least 12 characters."
          value={next}
          onChange={(event) => setNext(event.target.value)}
        />
        <Input
          label="Repeat new password"
          type="password"
          autoComplete="new-password"
          error={mismatch ? "Passwords do not match." : null}
          value={confirm}
          onChange={(event) => setConfirm(event.target.value)}
        />
        {error && <Alert>{error}</Alert>}
        <Button type="submit" variant="primary" loading={pending} disabled={!valid}>
          Change password
        </Button>
      </form>
    </Panel>
  );
}
