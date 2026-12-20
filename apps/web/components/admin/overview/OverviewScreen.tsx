"use client";

import React, { useState } from "react";
import Link from "next/link";
import { CircleDollarSign, Receipt, TrendingDown, TrendingUp, Trophy, Wallet } from "lucide-react";
import { overview, type OverviewPeriod } from "@/lib/admin/client";
import { useAdminResource } from "@/hooks/useAdminResource";
import {
  AreaChart,
  AsyncBlock,
  BarList,
  Badge,
  Button,
  DonutChart,
  PageHeader,
  Panel,
  SegmentedControl,
  StatGrid,
  StatTile,
  formatBucket,
  formatMoney,
  formatNumber,
  type ChartPoint,
} from "../ui";
import { methodLabel } from "../transactions/parts";

const PERIODS = ["week", "1m", "1yr", "lifetime"] as const satisfies readonly OverviewPeriod[];
const PERIOD_LABELS: Record<OverviewPeriod, string> = {
  week: "7 days",
  "1m": "30 days",
  "1yr": "12 months",
  lifetime: "Lifetime",
};

export function OverviewScreen() {
  const [period, setPeriod] = useState<OverviewPeriod>("1m");
  const { data, loading, error, refresh } = useAdminResource(() => overview.get(period), [period]);

  const totals = data?.totals;
  const change = totals?.month_change_pct ?? null;

  const points: ChartPoint<{ count: number }>[] =
    data?.series.map((point, _index, all) => ({
      label: formatBucket(
        point.bucket,
        data.granularity,
        // Add the year only when the window crosses one, to keep labels short.
        new Set(all.map((p) => p.bucket.slice(0, 4))).size > 1,
      ),
      value: point.revenue,
      meta: { count: point.count },
    })) ?? [];

  return (
    <>
      <PageHeader
        title="Overview"
        description="Revenue from completed payments. Pending and removed transactions are not counted."
        actions={
          <>
            <SegmentedControl
              options={PERIODS}
              value={period}
              onChange={setPeriod}
              labels={PERIOD_LABELS}
              size="sm"
            />
            <Link href="/admin/transactions/">
              <Button size="sm">All transactions</Button>
            </Link>
          </>
        }
      />

      <AsyncBlock loading={loading && !data} error={error} onRetry={refresh}>
        {data && totals && (
          <div className="space-y-6">
            <StatGrid>
              <StatTile
                label={`Revenue · ${PERIOD_LABELS[period]}`}
                value={formatMoney(data.series.reduce((sum, p) => sum + p.revenue, 0))}
                hint={`${formatNumber(data.series.reduce((sum, p) => sum + p.count, 0))} sales`}
                icon={<CircleDollarSign className="h-5 w-5" />}
              />
              <StatTile
                label="This month"
                value={formatMoney(totals.this_month)}
                hint={`Last month ${formatMoney(totals.prev_month)}`}
                icon={<Wallet className="h-5 w-5" />}
                delta={
                  change === null ? null : (
                    <Badge tone={change >= 0 ? "good" : "bad"}>
                      {change >= 0 ? <TrendingUp className="mr-1 inline h-3 w-3" /> : <TrendingDown className="mr-1 inline h-3 w-3" />}
                      {change >= 0 ? "+" : ""}
                      {change.toFixed(1)}%
                    </Badge>
                  )
                }
              />
              <StatTile
                label="Lifetime revenue"
                value={formatMoney(totals.revenue)}
                hint={`${formatNumber(totals.count)} completed payments`}
                icon={<Receipt className="h-5 w-5" />}
              />
              <StatTile
                label="Most sold plan"
                value={totals.top_plan ? totals.top_plan.label : "—"}
                hint={
                  totals.top_plan
                    ? `${formatNumber(totals.top_plan.count)} sales · ${totals.top_plan.share_pct}% of all payments`
                    : "No plan has sold yet"
                }
                icon={<Trophy className="h-5 w-5" />}
              />
            </StatGrid>

            <Panel title="Revenue" description={`Per ${data.granularity}, UTC`}>
              <AreaChart
                points={points}
                minMax={10}
                ariaLabel={`Revenue per ${data.granularity}`}
                yFormat={(value) => formatMoney(value)}
                renderTooltip={(point) => (
                  <div className="text-xs">
                    <p className="font-medium text-adm-text">{point.label}</p>
                    <p className="adm-nums text-adm-accent">{formatMoney(point.value)}</p>
                    <p className="text-adm-mute">{point.meta?.count ?? 0} sales</p>
                  </div>
                )}
              />
            </Panel>

            <div className="grid grid-cols-1 gap-6 xl:grid-cols-3">
              <Panel title="By plan" description={PERIOD_LABELS[period]}>
                <DonutChart
                  rows={data.by_plan.map((row) => ({ label: row.label, value: row.revenue }))}
                  format={formatMoney}
                  emptyLabel="No sales in this window."
                />
              </Panel>
              <Panel title="By coin" description={PERIOD_LABELS[period]}>
                <BarList
                  rows={data.by_coin.map((row) => ({
                    label: row.label,
                    value: row.revenue,
                    sublabel: `${row.count} sales`,
                  }))}
                  format={formatMoney}
                />
              </Panel>
              <Panel title="By payment method" description={PERIOD_LABELS[period]}>
                <BarList
                  rows={data.by_network.map((row) => ({
                    label: methodLabel(row.label),
                    value: row.revenue,
                    sublabel: `${row.count} sales`,
                  }))}
                  format={formatMoney}
                />
              </Panel>
            </div>
          </div>
        )}
      </AsyncBlock>
    </>
  );
}
