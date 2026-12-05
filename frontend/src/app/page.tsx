"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { apiFetch, StaffRole } from "@/lib/api";

type WorkspaceTab =
  | "RECEPTION"
  | "NURSE"
  | "WORKUP_DOC"
  | "MAIN_DOC"
  | "PHARMACIST"
  | "PRICE_COMPARATOR";

interface QueueItem {
  visit_id: string;
  token_number: number | null;
  receipt_number: string;
  status: string;
  patient_name: string;
  uhid: string;
  vitals: {
    bp_systolic: number | null;
    bp_diastolic: number | null;
    pulse_bpm: number | null;
    spo2_percent: number | null;
    temp_fahrenheit: number | null;
    weight_kg: number | null;
  };
  chief_complaint: string | null;
}

interface RxItem {
  id: string;
  salt_composition: string;
  brand_name: string;
  dosage_strength: string;
  schedule_class: string;
  dispensed_count: number;
  eligibility: {
    eligible: boolean;
    reason?: string;
    remaining_dispenses?: number;
    valid_until?: string;
  };
}

interface RxRecord {
  prescription_id: string;
  patient_name: string;
  signed_at: string;
  valid_until: string;
  items: RxItem[];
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

const TAB_TO_HEADER_ROLE: Record<WorkspaceTab, StaffRole> = {
  RECEPTION: "RECEPTION",
  NURSE: "NURSE",
  WORKUP_DOC: "WORKUP_DOC",
  MAIN_DOC: "MAIN_DOC",
  PHARMACIST: "PHARMACIST",
  PRICE_COMPARATOR: "PHARMACIST",
};

export default function ArogyaSyncWorkspacePage() {
  const [activeTab, setActiveTab] = useState<WorkspaceTab>("RECEPTION");
  const [clinicId, setClinicId] = useState("CLINIC-01");
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [selectedVisitId, setSelectedVisitId] = useState<string>("");
  const [feedback, setFeedback] = useState<string>("");
  const [errorMsg, setErrorMsg] = useState<string>("");

  // Reception form state
  const [uhid, setUhid] = useState("UHID-2001");
  const [fullName, setFullName] = useState("Rohan Sharma");
  const [mobileNumber, setMobileNumber] = useState("9876543210");
  const [gender, setGender] = useState("Male");
  const [receiptNumber, setReceiptNumber] = useState("RCPT-100001");
  const [feeInr, setFeeInr] = useState("500");

  // Nursing vitals state
  const [bpSys, setBpSys] = useState("120");
  const [bpDia, setBpDia] = useState("80");
  const [pulse, setPulse] = useState("74");
  const [spo2, setSpo2] = useState("99");

  // Work-up intake state
  const [complaint, setComplaint] = useState("Fever and throat pain for 2 days");
  const [allergies, setAllergies] = useState("None");

  // Doctor prescription state
  const [icd10, setIcd10] = useState("J02.9");
  const [diagnosisText, setDiagnosisText] = useState("Acute pharyngitis");
  const [saltName, setSaltName] = useState("Paracetamol");
  const [brandName, setBrandName] = useState("Generic PCM");
  const [strength, setStrength] = useState("650 mg");
  const [freqEn, setFreqEn] = useState("SOS for fever");
  const [freqHi, setFreqHi] = useState("बुखार होने पर एक गोली");
  const [durationDays, setDurationDays] = useState("5");
  const [scheduleClass, setScheduleClass] = useState("OTC");
  const [createdRxId, setCreatedRxId] = useState<string>("");
  const [bilingualPreview, setBilingualPreview] = useState<string>("");

  // Pharmacist 6-month lookup state
  const [lookupMobile, setLookupMobile] = useState("9876543210");
  const [rxRecords, setRxRecords] = useState<RxRecord[]>([]);

  // Price comparator state
  const [compSalt, setCompSalt] = useState("Paracetamol");
  const [compStrength, setCompStrength] = useState("650 mg");
  const [compQty, setCompQty] = useState("15");
  const [basketResult, setBasketResult] = useState<BasketCompareResponse | null>(null);

  const loadQueue = useCallback(async () => {
    try {
      const data = await apiFetch<{ queue: QueueItem[] }>(`/queue/${encodeURIComponent(clinicId)}`, {
        role: "RECEPTION",
      });
      setQueue(data.queue);
      if (data.queue.length > 0 && !selectedVisitId) {
        setSelectedVisitId(data.queue[0].visit_id);
      }
    } catch {
      // Keep UI usable even before initial visits exist
    }
  }, [clinicId, selectedVisitId]);

  useEffect(() => {
    loadQueue();
  }, [loadQueue]);

  function clearAlerts() {
    setFeedback("");
    setErrorMsg("");
  }

  async function handleReceptionSubmit(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    try {
      const res = await apiFetch<{ visit_id: string; receipt_number: string; status: string }>(
        "/reception/visits",
        {
          method: "POST",
          role: "RECEPTION",
          body: JSON.stringify({
            clinic_id: clinicId,
            uhid,
            full_name: fullName,
            mobile_number: mobileNumber,
            gender,
            receipt_number: receiptNumber,
            fee_amount_inr: Number(feeInr) || 0,
            consent_granted: true,
          }),
        }
      );
      setSelectedVisitId(res.visit_id);
      setReceiptNumber(`RCPT-${Date.now().toString().slice(-6)}`);
      setFeedback(`Receipt ${res.receipt_number} created (${res.status})`);
      await loadQueue();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to create visit");
    }
  }

  async function handleNursingVitals(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    if (!selectedVisitId) return setErrorMsg("Select a visit from the queue first.");
    try {
      const res = await apiFetch<{ token_number: number; status: string }>(
        `/nursing/visits/${selectedVisitId}/vitals-token`,
        {
          method: "POST",
          role: "NURSE",
          body: JSON.stringify({
            bp_systolic: Number(bpSys) || null,
            bp_diastolic: Number(bpDia) || null,
            pulse_bpm: Number(pulse) || null,
            spo2_percent: Number(spo2) || null,
          }),
        }
      );
      setFeedback(`Assigned Token #${res.token_number} (${res.status})`);
      await loadQueue();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to record vitals");
    }
  }

  async function handleWorkupSubmit(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    if (!selectedVisitId) return setErrorMsg("Select a visit from the queue first.");
    try {
      const res = await apiFetch<{ status: string }>(`/workup/visits/${selectedVisitId}/intake`, {
        method: "POST",
        role: "WORKUP_DOC",
        body: JSON.stringify({
          chief_complaint: complaint,
          known_allergies: allergies,
          mark_ready_for_doctor: true,
        }),
      });
      setFeedback(`Work-up saved (${res.status})`);
      await loadQueue();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to save work-up");
    }
  }

  async function handleStartConsult() {
    clearAlerts();
    if (!selectedVisitId) return setErrorMsg("Select a visit from the queue first.");
    try {
      const res = await apiFetch<{ status: string }>(
        `/doctor/visits/${selectedVisitId}/start-consultation`,
        { method: "POST", role: "MAIN_DOC" }
      );
      setFeedback(`Consultation started (${res.status})`);
      await loadQueue();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Cannot start consultation");
    }
  }

  async function handleSignRx(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    if (!selectedVisitId) return setErrorMsg("Select a visit from the queue first.");
    try {
      const res = await apiFetch<{ prescription_id: string; status: string }>(
        `/doctor/visits/${selectedVisitId}/sign-rx`,
        {
          method: "POST",
          role: "MAIN_DOC",
          body: JSON.stringify({
            diagnosis_icd10: icd10,
            diagnosis_text: diagnosisText,
            items: [
              {
                salt_composition: saltName,
                brand_name: brandName,
                dosage_strength: strength,
                frequency_en: freqEn,
                frequency_hi: freqHi,
                duration_days: Number(durationDays) || 5,
                schedule_class: scheduleClass,
                max_refills_allowed: scheduleClass === "SCHEDULE_H1" || scheduleClass === "SCHEDULE_X" ? 0 : 2,
              },
            ],
          }),
        }
      );
      setCreatedRxId(res.prescription_id);
      setFeedback(`Prescription signed (${res.status}) — ID: ${res.prescription_id}`);
      await loadQueue();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to sign prescription");
    }
  }

  async function handleFetchBilingualFhir() {
    clearAlerts();
    if (!createdRxId) return setErrorMsg("Sign a prescription first to fetch bilingual FHIR output.");
    try {
      const data = await apiFetch<Record<string, unknown>>(
        `/prescriptions/${createdRxId}/bilingual-fhir`,
        { role: "MAIN_DOC" }
      );
      setBilingualPreview(JSON.stringify(data, null, 2));
      setFeedback("Loaded bilingual English/Hindi Rx + FHIR R4 bundle.");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load bilingual Rx");
    }
  }

  async function handlePharmacyLookup(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    try {
      const data = await apiFetch<{ prescriptions: RxRecord[] }>(
        `/pharmacy/patients/${encodeURIComponent(lookupMobile)}/prescriptions-6m`,
        { role: "PHARMACIST" }
      );
      setRxRecords(data.prescriptions);
      setFeedback(`Found ${data.prescriptions.length} prescription(s) in the last 6 months.`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Lookup failed");
    }
  }

  async function handleDispenseItem(itemId: string) {
    clearAlerts();
    try {
      const res = await apiFetch<{ dispensed_count: number; visit_status: string }>(
        "/pharmacy/dispense",
        {
          method: "POST",
          role: "PHARMACIST",
          body: JSON.stringify({ prescription_item_id: itemId }),
        }
      );
      setFeedback(`Dispensed item (count: ${res.dispensed_count}, status: ${res.visit_status})`);
      const refreshed = await apiFetch<{ prescriptions: RxRecord[] }>(
        `/pharmacy/patients/${encodeURIComponent(lookupMobile)}/prescriptions-6m`,
        { role: "PHARMACIST" }
      );
      setRxRecords(refreshed.prescriptions);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Dispense blocked");
    }
  }

  async function handleCompareBasket(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    try {
      const res = await apiFetch<BasketCompareResponse>("/pharmacy/basket-compare", {
        method: "POST",
        role: "PHARMACIST",
        body: JSON.stringify({
          items: [
            {
              salt_composition: compSalt,
              dosage_strength: compStrength,
              quantity_units: Number(compQty) || 10,
            },
          ],
        }),
      });
      setBasketResult(res);
      setFeedback(`Potential savings: INR ${res.total_potential_savings_inr}`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Price comparison failed");
    }
  }

  const tabs: { id: WorkspaceTab; label: string }[] = [
    { id: "RECEPTION", label: "Reception" },
    { id: "NURSE", label: "Nursing" },
    { id: "WORKUP_DOC", label: "Work-Up" },
    { id: "MAIN_DOC", label: "Main Doctor" },
    { id: "PHARMACIST", label: "Pharmacist" },
    { id: "PRICE_COMPARATOR", label: "Price Comparator" },
  ];

  return (
    <main className="min-h-screen bg-slate-50 text-slate-900 p-6">
      <div className="max-w-6xl mx-auto space-y-6">
        <header className="flex flex-wrap items-center justify-between gap-4 bg-white p-5 rounded-xl border border-slate-200 shadow-sm">
          <div>
            <h1 className="text-2xl font-bold tracking-tight">ArogyaSync OPD &amp; Rx Workspace</h1>
            <p className="text-sm text-slate-600">
              Active Role Header: <span className="font-mono font-semibold">{TAB_TO_HEADER_ROLE[activeTab]}</span>
            </p>
          </div>
          <div className="flex items-center gap-2">
            <label className="text-sm font-medium text-slate-700" htmlFor="clinic-input">
              Clinic ID:
            </label>
            <input
              id="clinic-input"
              className="border border-slate-300 rounded-lg px-3 py-1.5 text-sm"
              value={clinicId}
              onChange={(e) => setClinicId(e.target.value)}
            />
            <Link
              href="/price-comparator"
              className="px-3 py-1.5 text-sm rounded-lg border border-slate-300 bg-white text-slate-800 hover:bg-slate-100"
            >
              Price Comparator
            </Link>
            <Link
              href="/patient-portal"
              className="px-3 py-1.5 text-sm rounded-lg border border-slate-300 bg-white text-slate-800 hover:bg-slate-100"
            >
              Patient Portal
            </Link>
            <button
              type="button"
              onClick={loadQueue}
              className="px-3 py-1.5 text-sm rounded-lg bg-slate-900 text-white hover:bg-slate-800"
            >
              Refresh Queue
            </button>
          </div>
        </header>

        <nav className="flex flex-wrap gap-2">
          {tabs.map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => {
                clearAlerts();
                setActiveTab(t.id);
              }}
              className={`px-4 py-2 rounded-lg text-sm font-medium border transition ${
                activeTab === t.id
                  ? "bg-blue-700 text-white border-blue-700"
                  : "bg-white text-slate-700 border-slate-300 hover:bg-slate-100"
              }`}
            >
              {t.label}
            </button>
          ))}
        </nav>

        {feedback && (
          <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-300 text-emerald-900 text-sm">
            {feedback}
          </div>
        )}
        {errorMsg && (
          <div className="p-3 rounded-lg bg-red-50 border border-red-300 text-red-900 text-sm">
            {errorMsg}
          </div>
        )}

        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <section className="lg:col-span-2 bg-white p-6 rounded-xl border border-slate-200 shadow-sm space-y-4">
            {activeTab === "RECEPTION" && (
              <form onSubmit={handleReceptionSubmit} className="space-y-4">
                <h2 className="text-lg font-semibold">Reception — Register Visit &amp; Issue Receipt</h2>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <input className="border p-2 rounded-lg text-sm" placeholder="UHID" value={uhid} onChange={(e) => setUhid(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="Patient Full Name" value={fullName} onChange={(e) => setFullName(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="Mobile Number" value={mobileNumber} onChange={(e) => setMobileNumber(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="Gender" value={gender} onChange={(e) => setGender(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="Receipt Number" value={receiptNumber} onChange={(e) => setReceiptNumber(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="Fee (INR)" value={feeInr} onChange={(e) => setFeeInr(e.target.value)} />
                </div>
                <button type="submit" className="px-4 py-2 rounded-lg bg-blue-700 text-white text-sm font-medium">
                  Create Visit Receipt
                </button>
              </form>
            )}

            {activeTab === "NURSE" && (
              <form onSubmit={handleNursingVitals} className="space-y-4">
                <h2 className="text-lg font-semibold">Nursing Station — Record Vitals &amp; Issue Token</h2>
                <p className="text-xs text-slate-500 font-mono">Selected Visit: {selectedVisitId || "None"}</p>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
                  <input className="border p-2 rounded-lg text-sm" placeholder="BP Systolic" value={bpSys} onChange={(e) => setBpSys(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="BP Diastolic" value={bpDia} onChange={(e) => setBpDia(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="Pulse BPM" value={pulse} onChange={(e) => setPulse(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="SpO2 %" value={spo2} onChange={(e) => setSpo2(e.target.value)} />
                </div>
                <button type="submit" className="px-4 py-2 rounded-lg bg-blue-700 text-white text-sm font-medium">
                  Save Vitals &amp; Assign Token
                </button>
              </form>
            )}

            {activeTab === "WORKUP_DOC" && (
              <form onSubmit={handleWorkupSubmit} className="space-y-4">
                <h2 className="text-lg font-semibold">Work-Up Doctor — Intake &amp; Triage</h2>
                <p className="text-xs text-slate-500 font-mono">Selected Visit: {selectedVisitId || "None"}</p>
                <input className="w-full border p-2 rounded-lg text-sm" placeholder="Chief Complaint" value={complaint} onChange={(e) => setComplaint(e.target.value)} />
                <input className="w-full border p-2 rounded-lg text-sm" placeholder="Known Allergies" value={allergies} onChange={(e) => setAllergies(e.target.value)} />
                <button type="submit" className="px-4 py-2 rounded-lg bg-blue-700 text-white text-sm font-medium">
                  Mark Ready for Doctor
                </button>
              </form>
            )}

            {activeTab === "MAIN_DOC" && (
              <div className="space-y-4">
                <div className="flex items-center justify-between">
                  <h2 className="text-lg font-semibold">Main Doctor — Consultation &amp; Bilingual Rx</h2>
                  <button
                    type="button"
                    onClick={handleStartConsult}
                    className="px-3 py-1.5 rounded-lg bg-slate-800 text-white text-xs font-medium"
                  >
                    Start Consultation
                  </button>
                </div>
                <form onSubmit={handleSignRx} className="space-y-3">
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <input className="border p-2 rounded-lg text-sm" placeholder="ICD-10 Code" value={icd10} onChange={(e) => setIcd10(e.target.value)} />
                    <input className="border p-2 rounded-lg text-sm" placeholder="Diagnosis" value={diagnosisText} onChange={(e) => setDiagnosisText(e.target.value)} />
                    <input className="border p-2 rounded-lg text-sm" placeholder="Salt Composition" value={saltName} onChange={(e) => setSaltName(e.target.value)} />
                    <input className="border p-2 rounded-lg text-sm" placeholder="Medicine Label" value={brandName} onChange={(e) => setBrandName(e.target.value)} />
                    <input className="border p-2 rounded-lg text-sm" placeholder="Strength" value={strength} onChange={(e) => setStrength(e.target.value)} />
                    <select className="border p-2 rounded-lg text-sm" value={scheduleClass} onChange={(e) => setScheduleClass(e.target.value)}>
                      <option value="OTC">OTC</option>
                      <option value="SCHEDULE_H">SCHEDULE_H</option>
                      <option value="SCHEDULE_H1">SCHEDULE_H1</option>
                      <option value="SCHEDULE_X">SCHEDULE_X</option>
                    </select>
                    <input className="border p-2 rounded-lg text-sm" placeholder="Frequency (EN)" value={freqEn} onChange={(e) => setFreqEn(e.target.value)} />
                    <input className="border p-2 rounded-lg text-sm" placeholder="Frequency (HI)" value={freqHi} onChange={(e) => setFreqHi(e.target.value)} />
                    <input className="border p-2 rounded-lg text-sm" placeholder="Duration (Days)" value={durationDays} onChange={(e) => setDurationDays(e.target.value)} />
                  </div>
                  <div className="flex flex-wrap gap-3">
                    <button type="submit" className="px-4 py-2 rounded-lg bg-blue-700 text-white text-sm font-medium">
                      Sign Prescription
                    </button>
                    <button
                      type="button"
                      onClick={handleFetchBilingualFhir}
                      className="px-4 py-2 rounded-lg bg-emerald-700 text-white text-sm font-medium"
                    >
                      Get Bilingual + FHIR Bundle
                    </button>
                  </div>
                </form>
                {bilingualPreview && (
                  <pre className="p-3 rounded-lg bg-slate-900 text-slate-100 text-xs overflow-x-auto max-h-64">
                    {bilingualPreview}
                  </pre>
                )}
              </div>
            )}

            {activeTab === "PHARMACIST" && (
              <div className="space-y-4">
                <h2 className="text-lg font-semibold">Pharmacist — 6-Month Rx Lookup &amp; Dispense</h2>
                <form onSubmit={handlePharmacyLookup} className="flex gap-2">
                  <input
                    className="flex-1 border p-2 rounded-lg text-sm"
                    placeholder="Patient Mobile Number"
                    value={lookupMobile}
                    onChange={(e) => setLookupMobile(e.target.value)}
                  />
                  <button type="submit" className="px-4 py-2 rounded-lg bg-blue-700 text-white text-sm font-medium">
                    Search 6M Rx
                  </button>
                </form>
                <div className="space-y-3">
                  {rxRecords.map((rx) => (
                    <div key={rx.prescription_id} className="border border-slate-200 rounded-lg p-3 space-y-2">
                      <div className="text-xs text-slate-500">
                        Rx ID: <span className="font-mono">{rx.prescription_id}</span> | Patient: {rx.patient_name}
                      </div>
                      {rx.items.map((it) => (
                        <div key={it.id} className="flex items-center justify-between bg-slate-50 p-2 rounded">
                          <div className="text-sm">
                            <span className="font-semibold">{it.brand_name}</span> ({it.salt_composition} {it.dosage_strength}) —{" "}
                            <span className="font-mono text-xs">{it.schedule_class}</span> | Dispensed: {it.dispensed_count}
                          </div>
                          <button
                            type="button"
                            onClick={() => handleDispenseItem(it.id)}
                            className="px-3 py-1 rounded bg-emerald-700 text-white text-xs font-medium hover:bg-emerald-800"
                          >
                            Dispense
                          </button>
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
              </div>
            )}

            {activeTab === "PRICE_COMPARATOR" && (
              <div className="space-y-4">
                <h2 className="text-lg font-semibold">Salt-Level Medicine Basket Price Comparator</h2>
                <form onSubmit={handleCompareBasket} className="grid grid-cols-1 sm:grid-cols-4 gap-2">
                  <input className="border p-2 rounded-lg text-sm" placeholder="Salt" value={compSalt} onChange={(e) => setCompSalt(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="Strength" value={compStrength} onChange={(e) => setCompStrength(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="Units" value={compQty} onChange={(e) => setCompQty(e.target.value)} />
                  <button type="submit" className="px-4 py-2 rounded-lg bg-blue-700 text-white text-sm font-medium">
                    Compare Prices
                  </button>
                </form>
                {basketResult && (
                  <div className="space-y-3">
                    <div className="p-3 rounded-lg bg-slate-100 text-sm flex flex-wrap gap-6">
                      <span>Lowest Total: <strong>INR {basketResult.lowest_basket_total_inr}</strong></span>
                      <span>Highest Total: <strong>INR {basketResult.highest_basket_total_inr}</strong></span>
                      <span>Potential Savings: <strong className="text-emerald-700">INR {basketResult.total_potential_savings_inr}</strong></span>
                    </div>
                    {basketResult.items.map((line, idx) => (
                      <div key={idx} className="border border-slate-200 rounded-lg p-3 space-y-2">
                        <div className="font-medium text-sm">
                          {line.salt_composition} ({line.dosage_strength}) × {line.quantity_units} units
                        </div>
                        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                          {line.all_options.map((opt) => (
                            <div key={opt.generic_option_id} className="border rounded p-2 text-xs bg-slate-50">
                              <div className="font-semibold">{opt.source_tier}</div>
                              <div>INR {opt.unit_price_inr}/unit (pack {opt.pack_size})</div>
                              <div className="font-mono mt-1">Est: INR {opt.estimated_cost_inr}</div>
                            </div>
                          ))}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </section>

          <aside className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm space-y-3">
            <h2 className="text-lg font-semibold">Today&apos;s Queue ({clinicId})</h2>
            {queue.length === 0 ? (
              <p className="text-sm text-slate-500">No visits recorded yet for today.</p>
            ) : (
              <ul className="space-y-2">
                {queue.map((item) => {
                  const selected = item.visit_id === selectedVisitId;
                  return (
                    <li key={item.visit_id}>
                      <button
                        type="button"
                        onClick={() => setSelectedVisitId(item.visit_id)}
                        className={`w-full text-left p-3 rounded-lg border transition ${
                          selected
                            ? "border-blue-600 bg-blue-50"
                            : "border-slate-200 hover:bg-slate-50"
                        }`}
                      >
                        <div className="flex items-center justify-between text-sm font-semibold">
                          <span>{item.patient_name}</span>
                          <span className="font-mono text-xs">
                            {item.token_number ? `Token #${item.token_number}` : "No Token"}
                          </span>
                        </div>
                        <div className="text-xs text-slate-600 mt-1">
                          {item.uhid} • <span className="font-mono">{item.status}</span>
                        </div>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </aside>
        </div>
      </div>
    </main>
  );
}
