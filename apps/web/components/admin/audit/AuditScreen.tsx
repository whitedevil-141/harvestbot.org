"use client";

import React, { useState } from "react";
import { ScrollText } from "lucide-react";
import { audit, type AuditEntry } from "@/lib/admin/client";
import { useAdminResource } from "@/hooks/useAdminResource";
import {
  AsyncBlock,
  Badge,
  JsonBlock,
  KeyValueList,
  Modal,
  PageHeader,
  Pagination,
  Panel,
  Select,
  Table,
  Td,
  Th,
  Tr,
  formatTimestamp,
  type Tone,
} from "../ui";

const PAGE_SIZE = 50;

const GROUPS = [
  { value: "", label: "Everything" },
  { value: "transaction.", label: "Transaction changes" },
  { value: "transactions.export", label: "CSV exports" },
  { value: "settings.", label: "Settings changes" },
  { value: "auth.", label: "Sign-ins and security" },
];

const toneFor = (action: string): Tone => {
  if (action.endsWith("void")) return "bad";
  if (action.endsWith("restore") || action.endsWith("manual_add")) return "accent";
  if (action.startsWith("settings.")) return "accent";
  if (action.startsWith("auth.")) return "neutral";
  return "neutral";
};

export function AuditScreen() {
  const [group, setGroup] = useState("");
  const [page, setPage] = useState(1);
  const [open, setOpen] = useState<AuditEntry | null>(null);

  const { data, loading, error, refresh } = useAdminResource(
    () => audit.list({ page, page_size: PAGE_SIZE, action: group || undefined }),
    [page, group],
  );

  return (
    <>
      <PageHeader
        title="Audit log"
        description="Every sign-in and every change to a transaction, with who did it and why. Entries cannot be edited or deleted."
      />

      <Panel
        padded={false}
        title="Activity"
        actions={
          <Select
            aria-label="Filter activity"
            value={group}
            onChange={(event) => {
              setGroup(event.target.value);
              setPage(1);
            }}
            options={GROUPS}
          />
        }
        footer={
          <Pagination
            total={data?.total ?? 0}
            limit={PAGE_SIZE}
            offset={(page - 1) * PAGE_SIZE}
            onOffset={(offset) => setPage(Math.floor(offset / PAGE_SIZE) + 1)}
            noun="entries"
          />
        }
      >
        <AsyncBlock
          loading={loading && !data}
          error={error}
          onRetry={refresh}
          isEmpty={data?.items.length === 0}
          emptyTitle="Nothing recorded yet."
        >
          <div className={loading ? "opacity-60 transition-opacity" : "transition-opacity"}>
            <Table
              minWidth="min-w-[56rem]"
              head={
                <>
                  <Th>When</Th>
                  <Th>Who</Th>
                  <Th>Action</Th>
                  <Th>Target</Th>
                  <Th>Reason</Th>
                </>
              }
            >
              {data?.items.map((entry) => (
                <Tr key={entry.id}>
                  <Td className="whitespace-nowrap">{formatTimestamp(entry.created_at)}</Td>
                  <Td>{entry.actor_email ?? "system"}</Td>
                  <Td>
                    <button
                      type="button"
                      onClick={() => setOpen(entry)}
                      className="outline-none focus-visible:underline"
                      aria-label={`Details for ${entry.action}`}
                    >
                      <Badge tone={toneFor(entry.action)}>{entry.action}</Badge>
                    </button>
                  </Td>
                  <Td className="font-mono text-xs">
                    {entry.entity_type ? `${entry.entity_type} #${entry.entity_id ?? "?"}` : "—"}
                  </Td>
                  <Td className="max-w-[18rem] truncate" >{entry.reason ?? "—"}</Td>
                </Tr>
              ))}
            </Table>
          </div>
        </AsyncBlock>
      </Panel>

      {open && (
        <Modal
          title={
            <span className="flex items-center gap-2">
              <ScrollText className="h-4 w-4 text-adm-accent" /> {open.action}
            </span>
          }
          size="lg"
          onClose={() => setOpen(null)}
        >
          <KeyValueList
            items={[
              ["When", formatTimestamp(open.created_at)],
              ["Who", open.actor_email ?? "system"],
              ["From", open.ip ?? "—"],
              ["Target", open.entity_type ? `${open.entity_type} #${open.entity_id ?? "?"}` : "—"],
              ["Reason", open.reason ?? "—"],
            ]}
          />
          {open.before && (
            <div>
              <p className="mb-1.5 text-xs font-medium text-adm-dim">Before</p>
              <JsonBlock value={open.before} />
            </div>
          )}
          {open.after && (
            <div>
              <p className="mb-1.5 text-xs font-medium text-adm-dim">After</p>
              <JsonBlock value={open.after} />
            </div>
          )}
        </Modal>
      )}
    </>
  );
}
