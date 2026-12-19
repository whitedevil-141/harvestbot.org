"use client";

import React, { useMemo, useState } from "react";
import { ArrowDown, ArrowUp, Download, Plus } from "lucide-react";
import { ApiError } from "@/lib/api";
import {
  saveBlob,
  transactions,
  type Transaction,
  type TransactionQuery,
  type TransactionStatusFilter,
} from "@/lib/admin/client";
import { useAdminResource, useDebouncedValue } from "@/hooks/useAdminResource";
import {
  AsyncBlock,
  Button,
  Input,
  PageHeader,
  Pagination,
  Panel,
  SearchInput,
  Select,
  Table,
  Td,
  Th,
  Tr,
  formatDateTime,
  formatMoney,
  formatNumber,
  useToast,
} from "../ui";
import { AddTransactionModal } from "./AddTransactionModal";
import { SourceBadge, StatusBadge } from "./parts";
import { ReasonModal } from "./ReasonModal";
import { TransactionDrawer } from "./TransactionDrawer";

type SortKey = NonNullable<TransactionQuery["sort"]>;
type Filters = {
  q: string;
  status: TransactionStatusFilter;
  coin: string;
  source: string;
  date_from: string;
  date_to: string;
};

const PAGE_SIZES = [25, 50, 100];
const EMPTY_FILTERS: Filters = { q: "", status: "active", coin: "", source: "", date_from: "", date_to: "" };

const STATUS_OPTIONS = [
  { value: "active", label: "Completed + pending" },
  { value: "completed", label: "Completed" },
  { value: "pending", label: "Pending" },
  { value: "voided", label: "Removed" },
  { value: "all", label: "Everything" },
];

export function TransactionsScreen() {
  const toast = useToast();
  const [filters, setFilters] = useState<Filters>(EMPTY_FILTERS);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);
  const [sort, setSort] = useState<SortKey>("verified_at");
  const [dir, setDir] = useState<"asc" | "desc">("desc");

  const [selected, setSelected] = useState<Transaction | null>(null);
  const [adding, setAdding] = useState(false);
  const [reason, setReason] = useState<{ mode: "remove" | "restore"; tx: Transaction } | null>(null);
  const [exporting, setExporting] = useState(false);

  // The search box types freely; the request trails it.
  const q = useDebouncedValue(filters.q.trim(), 300);

  const query = useMemo<TransactionQuery>(
    () => ({
      page,
      page_size: pageSize,
      sort,
      dir,
      status: filters.status,
      ...(q ? { q } : {}),
      ...(filters.coin ? { coin: filters.coin } : {}),
      ...(filters.source ? { source: filters.source as "auto" | "manual" } : {}),
      ...(filters.date_from ? { date_from: filters.date_from } : {}),
      ...(filters.date_to ? { date_to: filters.date_to } : {}),
    }),
    [page, pageSize, sort, dir, filters.status, filters.coin, filters.source, filters.date_from, filters.date_to, q],
  );

  const { data, loading, error, refresh } = useAdminResource(() => transactions.list(query), [JSON.stringify(query)]);

  const patchFilters = (patch: Partial<Filters>) => {
    setFilters((prev) => ({ ...prev, ...patch }));
    setPage(1);
  };

  const toggleSort = (key: SortKey) => {
    if (key === sort) setDir((prev) => (prev === "asc" ? "desc" : "asc"));
    else {
      setSort(key);
      setDir(key === "verified_at" || key === "amount" ? "desc" : "asc");
    }
    setPage(1);
  };

  const dirty =
    JSON.stringify({ ...filters, q: filters.q.trim() }) !== JSON.stringify(EMPTY_FILTERS);

  const exportCsv = async () => {
    setExporting(true);
    try {
      const { page: _p, page_size: _s, ...rest } = query;
      void _p;
      void _s;
      const { blob, filename, rows } = await transactions.exportCsv(rest);
      saveBlob(blob, filename);
      toast.success(`Exported ${formatNumber(rows)} rows.`);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Export failed.");
    } finally {
      setExporting(false);
    }
  };

  // After a mutation the list, the totals and the open drawer all have to agree.
  const applyChange = (message: string) => {
    setReason(null);
    setAdding(false);
    toast.success(message);
    void refresh();
  };

  const items = data?.items ?? [];
  const total = data?.total ?? 0;

  return (
    <>
      <PageHeader
        title="Transactions"
        description="Every payment, newest first. Add one that happened outside the automatic flow, or remove a mistaken one. Nothing is ever deleted."
        actions={
          <>
            <Button size="sm" loading={exporting} onClick={exportCsv}>
              <Download className="h-3.5 w-3.5" /> Export CSV
            </Button>
            <Button size="sm" variant="primary" onClick={() => setAdding(true)}>
              <Plus className="h-3.5 w-3.5" /> Add transaction
            </Button>
          </>
        }
      />

      <Panel
        padded={false}
        title={
          <span className="flex items-center gap-3">
            Results
            {data && (
              <span className="adm-nums text-xs font-normal text-adm-mute">
                {formatNumber(data.summary.count)} completed · {formatMoney(data.summary.revenue)}
              </span>
            )}
          </span>
        }
        actions={
          <SearchInput
            value={filters.q}
            onChange={(value) => patchFilters({ q: value })}
            placeholder="Reference, key, order id…"
            className="w-full sm:w-72"
          />
        }
        footer={
          <Pagination
            total={total}
            limit={pageSize}
            offset={(page - 1) * pageSize}
            onOffset={(offset) => setPage(Math.floor(offset / pageSize) + 1)}
            noun="transactions"
          />
        }
      >
        <div className="grid grid-cols-2 gap-3 border-b border-adm-line p-4 md:grid-cols-3 xl:grid-cols-6">
          <Select
            label="Status"
            value={filters.status}
            onChange={(event) => patchFilters({ status: event.target.value as TransactionStatusFilter })}
            options={STATUS_OPTIONS}
          />
          <Select
            label="Coin"
            value={filters.coin}
            onChange={(event) => patchFilters({ coin: event.target.value })}
            options={[
              { value: "", label: "All coins" },
              { value: "USDT", label: "USDT" },
              { value: "LTC", label: "LTC" },
            ]}
          />
          <Select
            label="Source"
            value={filters.source}
            onChange={(event) => patchFilters({ source: event.target.value })}
            options={[
              { value: "", label: "Any source" },
              { value: "auto", label: "Automatic" },
              { value: "manual", label: "Manual" },
            ]}
          />
          <Input
            label="From"
            type="date"
            value={filters.date_from}
            max={filters.date_to || undefined}
            onChange={(event) => patchFilters({ date_from: event.target.value })}
          />
          <Input
            label="To"
            type="date"
            value={filters.date_to}
            min={filters.date_from || undefined}
            onChange={(event) => patchFilters({ date_to: event.target.value })}
          />
          <div className="flex items-end gap-2">
            <Select
              label="Per page"
              value={String(pageSize)}
              onChange={(event) => {
                setPageSize(Number(event.target.value));
                setPage(1);
              }}
              options={PAGE_SIZES.map((n) => ({ value: String(n), label: String(n) }))}
            />
            {dirty && (
              <Button size="sm" variant="ghost" onClick={() => patchFilters({ ...EMPTY_FILTERS })}>
                Reset
              </Button>
            )}
          </div>
        </div>

        <AsyncBlock
          loading={loading && !data}
          error={error}
          onRetry={refresh}
          isEmpty={items.length === 0}
          emptyTitle={dirty ? "No transactions match these filters." : "No transactions yet."}
          emptyHint={dirty ? "Loosen a filter, or reset them all." : "Payments appear here as buyers complete checkout."}
        >
          <div className={loading ? "opacity-60 transition-opacity" : "transition-opacity"}>
            <Table
              minWidth="min-w-[60rem]"
              head={
                <>
                  <SortTh label="Date" k="verified_at" sort={sort} dir={dir} onSort={toggleSort} />
                  <Th>Reference</Th>
                  <SortTh label="Amount" k="amount" sort={sort} dir={dir} onSort={toggleSort} align="right" />
                  <Th>Plan</Th>
                  <SortTh label="Method" k="network" sort={sort} dir={dir} onSort={toggleSort} />
                  <SortTh label="Status" k="status" sort={sort} dir={dir} onSort={toggleSort} />
                  <Th>Source</Th>
                </>
              }
            >
              {items.map((tx) => {
                const { dateStr, timeStr } = formatDateTime(tx.verified_at);
                return (
                  <Tr key={tx.id} className={tx.status === "voided" ? "opacity-60" : ""}>
                    <Td className="whitespace-nowrap">
                      <button
                        type="button"
                        onClick={() => setSelected(tx)}
                        className="text-left outline-none focus-visible:underline"
                        aria-label={`Open transaction ${tx.reference_id}`}
                      >
                        <span className="block text-adm-text">{dateStr}</span>
                        <span className="block text-xs text-adm-mute">{timeStr}</span>
                      </button>
                    </Td>
                    <Td>
                      <button
                        type="button"
                        onClick={() => setSelected(tx)}
                        className="font-mono text-xs outline-none hover:text-adm-text focus-visible:underline"
                        title={tx.reference_id}
                        tabIndex={-1}
                      >
                        {shortRef(tx.reference_id)}
                      </button>
                    </Td>
                    <Td className="adm-nums text-right font-medium text-adm-text">
                      {formatMoney(tx.amount)} <span className="text-xs font-normal text-adm-mute">{tx.coin}</span>
                    </Td>
                    <Td>{tx.plan ?? "—"}</Td>
                    <Td>{tx.network ?? "—"}</Td>
                    <Td>
                      <StatusBadge status={tx.status} />
                    </Td>
                    <Td>
                      <SourceBadge source={tx.source} />
                    </Td>
                  </Tr>
                );
              })}
            </Table>
          </div>
        </AsyncBlock>
      </Panel>

      {selected && !reason && (
        <TransactionDrawer
          tx={selected}
          onClose={() => setSelected(null)}
          onRemove={() => setReason({ mode: "remove", tx: selected })}
          onRestore={() => setReason({ mode: "restore", tx: selected })}
        />
      )}

      {adding && (
        <AddTransactionModal
          onClose={() => setAdding(false)}
          onAdded={(tx) => {
            setSelected(tx);
            applyChange("Transaction added.");
          }}
        />
      )}

      {reason && (
        <ReasonModal
          mode={reason.mode}
          tx={reason.tx}
          onClose={() => setReason(null)}
          onDone={(tx) => {
            setSelected(tx);
            applyChange(reason.mode === "remove" ? "Transaction removed." : "Transaction restored.");
          }}
        />
      )}
    </>
  );
}

/** Long ids keep both ends: the prefix says what it is, the tail tells rows apart. */
const shortRef = (ref: string) => (ref.length <= 22 ? ref : `${ref.slice(0, 8)}…${ref.slice(-10)}`);

function SortTh({
  label,
  k,
  sort,
  dir,
  onSort,
  align = "left",
}: {
  label: string;
  k: SortKey;
  sort: SortKey;
  dir: "asc" | "desc";
  onSort: (key: SortKey) => void;
  align?: "left" | "right";
}) {
  const active = sort === k;
  return (
    <Th align={align}>
      <button
        type="button"
        onClick={() => onSort(k)}
        aria-label={`Sort by ${label}`}
        className={`inline-flex items-center gap-1 uppercase outline-none hover:text-adm-text focus-visible:text-adm-text ${
          active ? "text-adm-text" : ""
        }`}
      >
        {label}
        {active ? (
          dir === "asc" ? <ArrowUp className="h-3 w-3" /> : <ArrowDown className="h-3 w-3" />
        ) : null}
      </button>
    </Th>
  );
}
