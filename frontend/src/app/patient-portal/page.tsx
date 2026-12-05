"use client";

import React, { useState } from "react";
import Link from "next/link";
import { apiFetch } from "@/lib/api";

interface RxItemSummary {
  id: string;
  salt_composition: string;
  brand_name: string;
  dosage_strength: string;
  schedule_class: string;
  dispensed_count: number;
}

interface RxRecord {
  prescription_id: string;
  patient_name: string;
  signed_at: string;
  valid_until: string;
  items: RxItemSummary[];
}

interface BilingualLine {
  salt_composition?: string;
  brand_name?: string;
  dosage_strength?: string;
  frequency_en?: string;
  frequency_hi?: string;
  instructions_en?: string;
  instructions_hi?: string;
  duration_days?: number;
  tapering_instructions?: string | null;
  schedule_class?: string;
}

interface RawBilingualPayload {
  prescription_id?: string;
  patient_name?: string;
  uhid?: string;
  diagnosis_text?: string;
  diagnosis_icd10?: string;
  patient?: { full_name?: string; name?: string; uhid?: string };
  diagnosis?: { text?: string; description?: string; icd10?: string; code?: string };
  bilingual_items?: BilingualLine[];
  items?: BilingualLine[];
  fhir_r4_bundle?: Record<string, unknown>;
}

interface NormalizedBilingualPayload {
  prescription_id: string;
  patient_name: string;
  uhid: string;
  diagnosis_text: string;
  diagnosis_icd10: string;
  bilingual_items: BilingualLine[];
}

interface BasketOption {
  generic_option_id: string;
  source_tier: string;
  unit_price_inr: number;
  pack_size: number;
  estimated_cost_inr: number;
}

interface BasketLine {
  salt_composition: string;
  dosage_strength: string;
  quantity_units: number;
  potential_line_savings_inr: number;
  all_options: BasketOption[];
}

interface RxBasketComparison {
  prescription_id: string;
  currency: string;
  lowest_basket_total_inr: number;
  highest_basket_total_inr: number;
  total_potential_savings_inr: number;
  items: BasketLine[];
}

function normalizeBilingualPayload(raw: RawBilingualPayload): NormalizedBilingualPayload {
  const patientName =
    raw.patient_name ||
    raw.patient?.full_name ||
    raw.patient?.name ||
    "Patient";
  const uhid = raw.uhid || raw.patient?.uhid || "-";
  const diagnosisText =
    raw.diagnosis_text ||
    raw.diagnosis?.text ||
    raw.diagnosis?.description ||
    "General OPD Consultation";
  const diagnosisIcd10 =
    raw.diagnosis_icd10 ||
    raw.diagnosis?.icd10 ||
    raw.diagnosis?.code ||
    "R69";
  const lines = Array.isArray(raw.bilingual_items)
    ? raw.bilingual_items
    : Array.isArray(raw.items)
      ? raw.items
      : [];

  return {
    prescription_id: raw.prescription_id || "",
    patient_name: patientName,
    uhid,
    diagnosis_text: diagnosisText,
    diagnosis_icd10: diagnosisIcd10,
    bilingual_items: lines,
  };
}

function normalizeBasketLine(line: BasketLine, fallbackRxItems: RxItemSummary[]): BasketLine {
  if (Array.isArray(line.all_options) && line.all_options.length > 0) {
    return line;
  }
  const matchedRx = fallbackRxItems.find(
    (it) =>
      it.salt_composition.toLowerCase() === line.salt_composition.toLowerCase() ||
      line.salt_composition.toLowerCase().includes(it.salt_composition.toLowerCase().split(" ")[0] || "")
  );
  if (!matchedRx) return line;
  return {
    ...line,
    salt_composition: matchedRx.salt_composition,
    dosage_strength: line.dosage_strength || matchedRx.dosage_strength,
  };
}

import AuthGate from "@/components/AuthGate";
import type { AuthSession } from "@/lib/api";

function PatientPortalPage() {
  const [mobile, setMobile] = useState("9876543210");
  const [records, setRecords] = useState<RxRecord[]>([]);
  const [selectedRxId, setSelectedRxId] = useState("");
  const [bilingualRx, setBilingualRx] = useState<NormalizedBilingualPayload | null>(null);
  const [basketComp, setBasketComp] = useState<RxBasketComparison | null>(null);
  const [statusMsg, setStatusMsg] = useState("");
  const [errorMsg, setErrorMsg] = useState("");

  async function handleLookup(e: React.FormEvent) {
    e.preventDefault();
    setStatusMsg("");
    setErrorMsg("");
    try {
      const data = await apiFetch<{ prescriptions: RxRecord[] }>(
        `/pharmacy/patients/${encodeURIComponent(mobile.trim())}/prescriptions-6m`,
        { role: "PHARMACIST" }
      );
      setRecords(data.prescriptions);
      if (data.prescriptions.length > 0) {
        const firstId = data.prescriptions[0].prescription_id;
        setSelectedRxId(firstId);
        await loadRxDetails(firstId, data.prescriptions);
      } else {
        setBilingualRx(null);
        setBasketComp(null);
        setStatusMsg("No prescriptions found in the past 6 months for this mobile number.");
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to look up prescriptions");
    }
  }

  async function loadRxDetails(rxId: string, sourceRecords: RxRecord[] = records) {
    if (!rxId) return;
    setSelectedRxId(rxId);
    setErrorMsg("");
    const rxSummary = sourceRecords.find((r) => r.prescription_id === rxId);
    try {
      const [rawBilingual, basket] = await Promise.all([
        apiFetch<RawBilingualPayload>(`/prescriptions/${encodeURIComponent(rxId)}/bilingual-fhir`, {
          role: "MAIN_DOC",
        }),
        apiFetch<RxBasketComparison>(`/prescriptions/${encodeURIComponent(rxId)}/basket-compare`, {
          role: "PHARMACIST",
        }),
      ]);

      const normalized = normalizeBilingualPayload(rawBilingual);
      if (normalized.patient_name === "Patient" && rxSummary?.patient_name) {
        normalized.patient_name = rxSummary.patient_name;
      }
      if (normalized.bilingual_items.length === 0 && rxSummary?.items?.length) {
        normalized.bilingual_items = rxSummary.items.map((it) => ({
          salt_composition: it.salt_composition,
          brand_name: it.brand_name,
          dosage_strength: it.dosage_strength,
          duration_days: 5,
          schedule_class: it.schedule_class,
        }));
      }

      const normalizedBasket: RxBasketComparison = {
        ...basket,
        items: (basket.items || []).map((line) =>
          normalizeBasketLine(line, rxSummary?.items || [])
        ),
      };

      setBilingualRx(normalized);
      setBasketComp(normalizedBasket);
      setStatusMsg(`Loaded bilingual Rx and basket comparison for ${rxId}`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load prescription details");
    }
  }

  return (
    <main className="min-h-screen bg-slate-50 text-slate-900 p-6 print:bg-white print:p-0">
      <div className="max-w-5xl mx-auto space-y-6">
        <header className="flex flex-wrap items-center justify-between gap-4 bg-white p-5 rounded-xl border border-slate-200 shadow-sm print:hidden">
          <div>
            <h1 className="text-2xl font-bold tracking-tight">ArogyaSync Patient Portal</h1>
            <p className="text-sm text-slate-600">
              View bilingual English/Hindi prescriptions, compare medicine costs, and print Rx sheets
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Link
              href="/price-comparator"
              className="px-3.5 py-2 rounded-lg border border-slate-300 bg-white text-sm font-medium text-slate-800 hover:bg-slate-100"
            >
              Basket Comparator
            </Link>
            <Link
              href="/"
              className="px-3.5 py-2 rounded-lg border border-slate-300 bg-white text-sm font-medium text-slate-800 hover:bg-slate-100"
            >
              OPD Workspace
            </Link>
          </div>
        </header>

        <form
          onSubmit={handleLookup}
          className="bg-white p-5 rounded-xl border border-slate-200 shadow-sm flex flex-wrap gap-3 items-center print:hidden"
        >
          <input
            className="flex-1 min-w-[220px] border border-slate-300 rounded-lg px-3 py-2 text-sm"
            placeholder="Registered Mobile Number (e.g., 9876543210)"
            value={mobile}
            onChange={(e) => setMobile(e.target.value)}
          />
          <button
            type="submit"
            className="px-4 py-2 rounded-lg bg-blue-700 text-white text-sm font-medium hover:bg-blue-800"
          >
            Find Prescriptions
          </button>
          {bilingualRx && (
            <button
              type="button"
              onClick={() => window.print()}
              className="px-4 py-2 rounded-lg bg-slate-900 text-white text-sm font-medium hover:bg-slate-800"
            >
              Print / Save PDF
            </button>
          )}
        </form>

        {statusMsg && (
          <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-300 text-emerald-900 text-sm print:hidden">
            {statusMsg}
          </div>
        )}
        {errorMsg && (
          <div className="p-3 rounded-lg bg-red-50 border border-red-300 text-red-900 text-sm print:hidden">
            {errorMsg}
          </div>
        )}

        {records.length > 0 && (
          <section className="bg-white p-4 rounded-xl border border-slate-200 shadow-sm flex flex-wrap items-center gap-2 print:hidden">
            <span className="text-xs font-semibold uppercase tracking-wide text-slate-500 mr-2">
              Recent Prescriptions:
            </span>
            {records.map((r) => (
              <button
                key={r.prescription_id}
                type="button"
                onClick={() => loadRxDetails(r.prescription_id)}
                className={`px-3 py-1.5 rounded-lg text-xs font-mono border ${
                  selectedRxId === r.prescription_id
                    ? "bg-blue-700 text-white border-blue-700"
                    : "bg-slate-50 text-slate-800 border-slate-300 hover:bg-slate-100"
                }`}
              >
                {r.prescription_id.slice(0, 8)}... ({r.items.length} items)
              </button>
            ))}
          </section>
        )}

        {bilingualRx && (
          <section className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm space-y-4">
            <div className="border-b border-slate-200 pb-3 flex flex-wrap justify-between gap-2">
              <div>
                <h2 className="text-lg font-bold">Bilingual Prescription Summary</h2>
                <p className="text-sm text-slate-600">
                  Patient: <strong>{bilingualRx.patient_name}</strong> • UHID:{" "}
                  <span className="font-mono">{bilingualRx.uhid}</span>
                </p>
              </div>
              <div className="text-xs text-slate-600 font-mono">
                Dx: {bilingualRx.diagnosis_icd10} — {bilingualRx.diagnosis_text}
              </div>
            </div>

            <div className="space-y-3">
              {bilingualRx.bilingual_items.map((med, idx) => {
                const title = med.brand_name || med.salt_composition || "Medication";
                const salt = med.salt_composition || title;
                const strength = med.dosage_strength || "As prescribed";
                const enText = med.frequency_en || med.instructions_en || "As directed";
                const hiText = med.frequency_hi || med.instructions_hi || "निर्देशानुसार";
                const duration = med.duration_days ?? 5;

                return (
                  <div key={idx} className="border border-slate-200 rounded-lg p-3.5 bg-slate-50 space-y-1">
                    <div className="font-semibold text-sm">
                      {title} ({salt} • {strength})
                    </div>
                    <div className="text-xs text-slate-700">
                      <strong>EN:</strong> {enText} • <strong>HI:</strong> {hiText} •{" "}
                      <strong>Duration:</strong> {duration} days
                    </div>
                    {med.tapering_instructions && (
                      <div className="text-xs text-amber-800 font-medium">
                        Tapering: {med.tapering_instructions}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </section>
        )}

        {basketComp && (
          <section className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm space-y-4 print:hidden">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-lg font-bold">Prescription Basket Price Comparison</h2>
              <div className="text-sm font-semibold text-emerald-700">
                Potential Savings: {basketComp.currency} {basketComp.total_potential_savings_inr}
              </div>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm bg-slate-50 p-3 rounded-lg border border-slate-200">
              <div>
                Lowest Total: <strong>{basketComp.currency} {basketComp.lowest_basket_total_inr}</strong>
              </div>
              <div>
                Highest Total: <strong>{basketComp.currency} {basketComp.highest_basket_total_inr}</strong>
              </div>
            </div>
            <div className="space-y-2">
              {basketComp.items.map((line, idx) => (
                <div key={idx} className="border border-slate-200 rounded-lg p-3 text-xs flex flex-wrap justify-between gap-2">
                  <div>
                    <span className="font-semibold">{line.salt_composition}</span> ({line.dosage_strength} ×{" "}
                    {line.quantity_units} units)
                  </div>
                  <div className="font-mono text-slate-700">
                    {line.all_options && line.all_options.length > 0
                      ? `Best: ${basketComp.currency} ${line.all_options[0].estimated_cost_inr} (${line.all_options[0].source_tier})`
                      : "No catalog match"}
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}
      </div>
    </main>
  );
}


export default function ProtectedPatientPortalRoute() {
  return (
    <AuthGate title="Patient Portal">
      {(_session: AuthSession) => <normalizeBilingualPayload />}
    </AuthGate>
  );
}
