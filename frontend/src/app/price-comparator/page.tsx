"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { apiFetch } from "@/lib/api";

interface BasketRowInput {
  salt_composition: string;
  dosage_strength: string;
  quantity_units: number;
}

interface BasketOption {
  generic_option_id: string;
  source_tier: string;
  unit_price_inr: number;
  pack_size: number;
  estimated_cost_inr: number;
}

interface BasketLineResult {
  salt_composition: string;
  dosage_strength: string;
  quantity_units: number;
  matches_found: number;
  cheapest_option: BasketOption | null;
  potential_line_savings_inr: number;
  all_options: BasketOption[];
}

interface BasketCompareResponse {
  currency: string;
  lowest_basket_total_inr: number;
  highest_basket_total_inr: number;
  total_potential_savings_inr: number;
  items: BasketLineResult[];
}

interface SplitOrderItemResult {
  salt_composition: string;
  dosage_strength: string;
  canonical_salt_key: string;
  total_required_units: number;
  local_bridge_units: number;
  online_units: number;
  local_packs: number;
  online_packs: number;
  local_total_inr: number;
  online_total_inr: number;
  combined_total_inr: number;
  best_local_platform: string;
  best_online_platform: string;
  savings_vs_local_only_inr: number;
  savings_vs_online_only_inr: number;
}

interface SplitOrderResponse {
  recommended_strategy: "SPLIT_ORDER" | "LOCAL_ONLY" | "ONLINE_ONLY";
  total_local_only_inr: number;
  total_online_only_inr: number;
  total_split_order_inr: number;
  total_savings_vs_local_only_inr: number;
  total_savings_vs_online_only_inr: number;
  items: SplitOrderItemResult[];
}

import AuthGate from "@/components/AuthGate";
import type { AuthSession } from "@/lib/api";

function DedicatedPriceComparatorPage() {
  const [confirmedDays, setConfirmedDays] = useState<number>(7);
  const [rows, setRows] = useState<BasketRowInput[]>([
    { salt_composition: "Paracetamol", dosage_strength: "650 mg", quantity_units: 15 },
    { salt_composition: "Amoxicillin", dosage_strength: "500 mg", quantity_units: 10 },
  ]);
  const [result, setResult] = useState<BasketCompareResponse | null>(null);
  const [errorMsg, setErrorMsg] = useState<string>("");

  // Split-Order Optimizer state
  const [splitOrderBridgeDays, setSplitOrderBridgeDays] = useState(2);
  const [splitOrderConfirmedDays, setSplitOrderConfirmedDays] = useState<number | null>(null);
  const [splitOrderResult, setSplitOrderResult] = useState<SplitOrderResponse | null>(null);
  const [splitOrderLoading, setSplitOrderLoading] = useState(false);

  useEffect(() => {
    if (!errorMsg) return;
    const timer = window.setTimeout(() => setErrorMsg(""), 4500);
    return () => window.clearTimeout(timer);
  }, [errorMsg]);
  const [loading, setLoading] = useState<boolean>(false);

  function updateRow(index: number, patch: Partial<BasketRowInput>) {
    setRows((prev) => prev.map((r, i) => (i === index ? { ...r, ...patch } : r)));
  }

  function addRow() {
    setRows((prev) => [...prev, { salt_composition: "Metformin", dosage_strength: "500 mg", quantity_units: 20 }]);
  }

  function removeRow(index: number) {
    setRows((prev) => (prev.length > 1 ? prev.filter((_, i) => i !== index) : prev));
  }

  async function handleCompare(e: React.FormEvent) {
    e.preventDefault();
    setErrorMsg("");
    setLoading(true);
    try {
      const cleaned = rows
        .map((r) => ({
          salt_composition: r.salt_composition.trim(),
          dosage_strength: r.dosage_strength.trim(),
          quantity_units: Math.max(1, Number(r.quantity_units) || 1),
        }))
        .filter((r) => r.salt_composition && r.dosage_strength);

      const data = await apiFetch<BasketCompareResponse>("/pharmacy/basket-compare", {
        method: "POST",
        body: JSON.stringify({ items: cleaned }),
      });
      setResult(data);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to compare basket");
    } finally {
      setLoading(false);
    }
  }

  async function handleSplitOrder(e: React.FormEvent) {
    e.preventDefault();
    setErrorMsg("");
    setSplitOrderLoading(true);
    try {
      const cleaned = rows
        .map((r) => ({
          salt_composition: r.salt_composition.trim(),
          dosage_strength: r.dosage_strength.trim(),
          quantity_units: Math.max(1, Number(r.quantity_units) || 1),
          prescribed_days: splitOrderConfirmedDays || undefined,
        }))
        .filter((r) => r.salt_composition && r.dosage_strength);

      const data = await apiFetch<SplitOrderResponse>("/pharmacy/basket-split-order", {
        method: "POST",
        body: JSON.stringify({
          items: cleaned,
          local_bridge_days: splitOrderBridgeDays,
          confirmed_days: splitOrderConfirmedDays || undefined,
        }),
      });
      setSplitOrderResult(data);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Split-order optimization failed");
    } finally {
      setSplitOrderLoading(false);
    }
  }

  return (
    <main className="min-h-screen bg-slate-50 text-slate-900 p-6">
      <div className="max-w-5xl mx-auto space-y-6">
        <header className="flex flex-wrap items-center justify-between gap-4 bg-white p-5 rounded-xl border border-slate-200 shadow-sm">
          <div>
            <h1 className="text-2xl font-bold tracking-tight">Salt-Level Medicine Basket Price Comparator</h1>
            <p className="text-sm text-slate-600">
              Compare equivalent generic salt &amp; strength options across unit quantities
            </p>
          </div>
          <Link
            href="/"
            className="px-4 py-2 rounded-lg border border-slate-300 bg-white text-sm font-medium text-slate-800 hover:bg-slate-100"
          >
            Back to OPD Workspace
          </Link>
        </header>

        {errorMsg && (
          <div className="p-3 rounded-lg bg-red-50 border border-red-300 text-red-900 text-sm">
            {errorMsg}
          </div>
        )}

        <form onSubmit={handleCompare} className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm space-y-4">
          <div className="space-y-3">
            {rows.map((row, idx) => (
              <div key={idx} className="grid grid-cols-1 sm:grid-cols-12 gap-3 items-center">
                <input
                  className="sm:col-span-5 border border-slate-300 rounded-lg px-3 py-2 text-sm"
                  placeholder="Salt composition (e.g., Paracetamol)"
                  value={row.salt_composition}
                  onChange={(e) => updateRow(idx, { salt_composition: e.target.value })}
                />
                <input
                  className="sm:col-span-3 border border-slate-300 rounded-lg px-3 py-2 text-sm"
                  placeholder="Strength (e.g., 650 mg)"
                  value={row.dosage_strength}
                  onChange={(e) => updateRow(idx, { dosage_strength: e.target.value })}
                />
                <input
                  type="number"
                  min={1}
                  className="sm:col-span-2 border border-slate-300 rounded-lg px-3 py-2 text-sm"
                  value={row.quantity_units}
                  onChange={(e) => updateRow(idx, { quantity_units: Number(e.target.value) || 1 })}
                />
                <button
                  type="button"
                  onClick={() => removeRow(idx)}
                  className="sm:col-span-2 px-3 py-2 rounded-lg border border-slate-300 text-sm text-slate-700 hover:bg-slate-100"
                >
                  Remove
                </button>
              </div>
            ))}
          </div>

          <div className="flex flex-wrap gap-3 pt-2">
            <button
              type="button"
              onClick={addRow}
              className="px-4 py-2 rounded-lg border border-slate-300 bg-white text-sm font-medium hover:bg-slate-100"
            >
              + Add Medicine Row
            </button>
            <button
              type="submit"
              disabled={loading}
              className="px-5 py-2 rounded-lg bg-blue-700 text-white text-sm font-medium hover:bg-blue-800 disabled:opacity-50"
            >
              {loading ? "Comparing..." : "Compare Basket"}
            </button>
          </div>
        </form>

        {result && (
          <section className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm space-y-4">
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
              <div className="p-4 rounded-lg bg-slate-50 border border-slate-200">
                <div className="text-xs text-slate-500">Lowest Basket Total</div>
                <div className="text-xl font-bold mt-1">
                  {result.currency} {result.lowest_basket_total_inr}
                </div>
              </div>
              <div className="p-4 rounded-lg bg-slate-50 border border-slate-200">
                <div className="text-xs text-slate-500">Highest Basket Total</div>
                <div className="text-xl font-bold mt-1">
                  {result.currency} {result.highest_basket_total_inr}
                </div>
              </div>
              <div className="p-4 rounded-lg bg-emerald-50 border border-emerald-200">
                <div className="text-xs text-emerald-800">Potential Basket Savings</div>
                <div className="text-xl font-bold text-emerald-700 mt-1">
                  {result.currency} {result.total_potential_savings_inr}
                </div>
              </div>
            </div>

            <div className="space-y-3">
              {result.items.map((line, idx) => (
                <div key={idx} className="border border-slate-200 rounded-lg p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="font-semibold text-sm">
                      {line.salt_composition} • {line.dosage_strength} × {line.quantity_units} units
                    </div>
                    <div className="text-xs font-medium text-emerald-700">
                      Line Savings: {result.currency} {line.potential_line_savings_inr}
                    </div>
                  </div>

                  {line.matches_found === 0 ? (
                    <p className="text-xs text-slate-500">No synthetic catalog match for this exact salt and strength.</p>
                  ) : (
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                      {line.all_options.map((opt) => (
                        <div key={opt.generic_option_id} className="border border-slate-200 rounded-lg p-3 bg-slate-50 text-xs">
                          <div className="font-semibold text-slate-900">{opt.source_tier}</div>
                          <div className="text-slate-600 mt-0.5">
                            {result.currency} {opt.unit_price_inr}/unit • Pack {opt.pack_size}
                          </div>
                          <div className="font-mono font-semibold text-slate-900 mt-2">
                            Total: {result.currency} {opt.estimated_cost_inr}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </section>
        )}

        {/* Smart Split-Order Optimizer */}
        <hr className="border-slate-200" />
        <div className="space-y-4">
          <h2 className="text-lg font-semibold text-violet-800">Smart Split-Order Optimizer</h2>
          <form onSubmit={handleSplitOrder} className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm space-y-4">
            <div className="space-y-3">
              {rows.map((row, idx) => (
                <div key={idx} className="grid grid-cols-1 sm:grid-cols-12 gap-3 items-center">
                  <input
                    className="sm:col-span-4 border border-slate-300 rounded-lg px-3 py-2 text-sm"
                    placeholder="Salt composition (e.g., Paracetamol)"
                    value={row.salt_composition}
                    onChange={(e) => updateRow(idx, { salt_composition: e.target.value })}
                  />
                  <input
                    className="sm:col-span-3 border border-slate-300 rounded-lg px-3 py-2 text-sm"
                    placeholder="Strength (e.g., 650 mg)"
                    value={row.dosage_strength}
                    onChange={(e) => updateRow(idx, { dosage_strength: e.target.value })}
                  />
                  <input
                    type="number"
                    min={1}
                    className="sm:col-span-2 border border-slate-300 rounded-lg px-3 py-2 text-sm"
                    value={row.quantity_units}
                    onChange={(e) => updateRow(idx, { quantity_units: Number(e.target.value) || 1 })}
                  />
                  <button
                    type="button"
                    onClick={() => removeRow(idx)}
                    className="sm:col-span-3 px-3 py-2 rounded-lg border border-slate-300 text-sm text-slate-700 hover:bg-slate-100"
                  >
                    Remove
                  </button>
                </div>
              ))}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-5 gap-3 pt-2">
              <button
                type="button"
                onClick={addRow}
                className="px-4 py-2 rounded-lg border border-slate-300 bg-white text-sm font-medium hover:bg-slate-100"
              >
                + Add Medicine Row
              </button>
              <input
                type="number"
                min={0}
                max={14}
                className="border border-slate-300 rounded-lg px-3 py-2 text-sm"
                placeholder="Bridge Days (0-14)"
                value={splitOrderBridgeDays}
                onChange={(e) => setSplitOrderBridgeDays(Math.min(14, Math.max(0, Number(e.target.value) || 0)))}
              />
              <input
                type="number"
                min={1}
                max={180}
                className="border border-slate-300 rounded-lg px-3 py-2 text-sm"
                placeholder="Confirmed Days (optional)"
                value={splitOrderConfirmedDays || ""}
                onChange={(e) => setSplitOrderConfirmedDays(e.target.value ? Number(e.target.value) : null)}
              />
              <button
                type="button"
                onClick={() => setSplitOrderResult(null)}
                className="px-4 py-2 rounded-lg border border-slate-300 text-sm font-medium hover:bg-slate-100"
              >
                Clear Results
              </button>
              <button
                type="submit"
                disabled={splitOrderLoading}
                className="px-5 py-2 rounded-lg bg-violet-700 text-white text-sm font-medium hover:bg-violet-800 disabled:opacity-50"
              >
                {splitOrderLoading ? "Optimizing..." : "Optimize Split-Order"}
              </button>
            </div>
          </form>

          {splitOrderResult && (
            <section className="bg-white p-6 rounded-xl border border-violet-200 shadow-sm space-y-4">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-slate-900">
                  Smart Split-Order Optimizer
                </span>
                <span className={`px-2 py-0.5 rounded text-xs font-medium ${
                  splitOrderResult.recommended_strategy === "SPLIT_ORDER" ? "bg-violet-700 text-white" :
                  splitOrderResult.recommended_strategy === "LOCAL_ONLY" ? "bg-emerald-700 text-white" :
                  "bg-blue-700 text-white"
                }`}>
                  {splitOrderResult.recommended_strategy}
                </span>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-4 gap-4">
                <div className="p-4 rounded-lg bg-white border border-slate-200">
                  <div className="text-xs text-slate-500">Local Only Total</div>
                  <div className="text-xl font-bold mt-1 text-slate-900">
                    ₹{splitOrderResult.total_local_only_inr}
                  </div>
                </div>
                <div className="p-4 rounded-lg bg-white border border-slate-200">
                  <div className="text-xs text-slate-500">Online Only Total</div>
                  <div className="text-xl font-bold mt-1 text-blue-800">
                    ₹{splitOrderResult.total_online_only_inr}
                  </div>
                </div>
                <div className="p-4 rounded-lg bg-white border border-slate-200">
                  <div className="text-xs text-slate-500">Split-Order Total</div>
                  <div className="text-xl font-bold mt-1 text-violet-800">
                    ₹{splitOrderResult.total_split_order_inr}
                  </div>
                </div>
                <div className="p-4 rounded-lg bg-emerald-50 border border-emerald-200">
                  <div className="text-xs text-emerald-800">Savings vs Best</div>
                  <div className="text-xl font-bold text-emerald-700 mt-1">
                    ₹{Math.max(splitOrderResult.total_savings_vs_local_only_inr, splitOrderResult.total_savings_vs_online_only_inr)}
                  </div>
                </div>
              </div>

              <div className="space-y-3">
                {splitOrderResult.items.map((item, idx) => (
                  <div key={idx} className="border border-slate-200 rounded-lg p-4 space-y-3">
                    <div className="font-semibold text-sm">
                      {item.salt_composition} ({item.dosage_strength}) — Total Units: {item.total_required_units}
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-xs">
                      <div className="p-3 rounded bg-emerald-50 border border-emerald-200">
                        <div className="font-semibold text-emerald-900">Local Bridge ({item.best_local_platform})</div>
                        <div>Packs: {item.local_packs} × {item.local_bridge_units / item.local_packs} units = {item.local_bridge_units} units</div>
                        <div className="font-mono mt-1 text-slate-900">₹{item.local_total_inr}</div>
                      </div>
                      <div className="p-3 rounded bg-blue-50 border border-blue-200">
                        <div className="font-semibold text-blue-900">Online ({item.best_online_platform})</div>
                        <div>Packs: {item.online_packs} × {item.online_units / item.online_packs} units = {item.online_units} units</div>
                        <div className="font-mono mt-1 text-slate-900">₹{item.online_total_inr}</div>
                      </div>
                    </div>
                    <div className="text-xs text-slate-600 flex flex-wrap gap-4">
                      <span>Combined: <strong>₹{item.combined_total_inr}</strong></span>
                      <span>vs Local: <strong className={item.savings_vs_local_only_inr > 0 ? "text-emerald-700" : "text-red-700"}>₹{item.savings_vs_local_only_inr > 0 ? "+" : ""}{item.savings_vs_local_only_inr}</strong></span>
                      <span>vs Online: <strong className={item.savings_vs_online_only_inr > 0 ? "text-emerald-700" : "text-red-700"}>₹{item.savings_vs_online_only_inr > 0 ? "+" : ""}{item.savings_vs_online_only_inr}</strong></span>
                    </div>
                  </div>
                ))}
              </div>
            </section>
          )}
        </div>
      </div>
      <section className="mt-6 rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex flex-wrap items-center justify-between gap-4 print:hidden">
        <div className="flex flex-wrap items-center gap-3">
          <label className="text-xs font-medium text-slate-700">
            Patient Confirmed Days:
            <input
              type="number"
              min={1}
              max={180}
              value={confirmedDays}
              onChange={(e) => setConfirmedDays(Math.max(1, Number(e.target.value) || 1))}
              className="ml-2 w-20 rounded border border-slate-300 px-2 py-1 text-sm text-slate-900"
            />
          </label>
          <span className="text-xs text-slate-600">
            Compares prescribed vs. confirmed days across Jan Aushadhi, Day-0 Local Pharmacy, and Online delivery arrival days.
          </span>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => window.print()}
            className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
          >
            Print / Save PDF
          </button>
        </div>
      </section>
    </main>
  );
}


export default function ProtectedPriceComparatorPage() {
  return (
    <AuthGate title="Price Comparator">
      {(_session: AuthSession) => <DedicatedPriceComparatorPage />}
    </AuthGate>
  );
}
