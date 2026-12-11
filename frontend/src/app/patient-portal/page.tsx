"use client";

import React, { useEffect, useState, useRef, useCallback } from "react";
import Link from "next/link";
import { patientApiFetch, loginWithPortalCredentials, getStoredPatientSession, clearPatientSession, type PatientSession } from "@/lib/api";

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
  prescription_id: string;
  recommended_strategy: "SPLIT_ORDER" | "LOCAL_ONLY" | "ONLINE_ONLY";
  total_local_only_inr: number;
  total_online_only_inr: number;
  total_split_order_inr: number;
  total_savings_vs_local_only_inr: number;
  total_savings_vs_online_only_inr: number;
  items: SplitOrderItemResult[];
}

interface LiveQueueData {
  visit_id: string;
  token_number: number | null;
  status: string;
  receipt_number: string;
  patient_name: string;
  queue_position: number | null;
  queue_total: number | null;
  currently_serving_token: number | null;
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

function PatientPortalPage() {
  // Auth state
  const [patientSession, setPatientSession] = useState<PatientSession | null>(null);
  const [loginId, setLoginId] = useState("");
  const [passcode, setPasscode] = useState("");
  const [loginError, setLoginError] = useState("");
  const [loginLoading, setLoginLoading] = useState(false);

  // Data state
  const [records, setRecords] = useState<RxRecord[]>([]);
  const [selectedRxId, setSelectedRxId] = useState("");
  const [bilingualRx, setBilingualRx] = useState<NormalizedBilingualPayload | null>(null);
  const [basketComp, setBasketComp] = useState<RxBasketComparison | null>(null);
  const [statusMsg, setStatusMsg] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  const [confirmedDays, setConfirmedDays] = useState<number>(7);
  const [localPharmacyDays, setLocalPharmacyDays] = useState<number>(2);
  const [deliveryEtaDays, setDeliveryEtaDays] = useState<number>(3);
  const [clinicId, setClinicId] = useState<string>("CLINIC-01");
  const [splitOrder, setSplitOrder] = useState<SplitOrderResponse | null>(null);
  const [splitOrderLoading, setSplitOrderLoading] = useState<string | null>(null);
  const [liveQueueItem, setLiveQueueItem] = useState<LiveQueueData | null>(null);

  // Refs for auto-scroll and focus
  const errorRef = useRef<HTMLDivElement>(null);
  const successRef = useRef<HTMLDivElement>(null);
  const statusRef = useRef<HTMLDivElement>(null);
  const loginErrorRef = useRef<HTMLDivElement>(null);

  // Auto-load patient session on mount
  useEffect(() => {
    const session = getStoredPatientSession();
    if (session) {
      setPatientSession(session);
    }
  }, []);

  // Auto-scroll and focus for status/error messages
  useEffect(() => {
    if (!statusMsg) return;
    statusRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    statusRef.current?.focus({ preventScroll: true });
  }, [statusMsg]);

  useEffect(() => {
    if (!errorMsg) return;
    errorRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    errorRef.current?.focus({ preventScroll: true });
  }, [errorMsg]);

  useEffect(() => {
    if (!loginError) return;
    loginErrorRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    loginErrorRef.current?.focus({ preventScroll: true });
  }, [loginError]);

  async function handleLogin(e: React.FormEvent) {
    e.preventDefault();
    setLoginError("");
    setLoginLoading(true);
    try {
      const session = await loginWithPortalCredentials(loginId.trim(), passcode);
      setPatientSession(session);
      setLoginId("");
      setPasscode("");
      // Auto-fetch history after login
      await handleLoadFullHistory(session.patient_id);
      setStatusMsg(`Welcome, ${session.patient_name}!`);
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : "Login failed");
    } finally {
      setLoginLoading(false);
    }
  }

  function handleLogout() {
    clearPatientSession();
    setPatientSession(null);
    setRecords([]);
    setBilingualRx(null);
    setBasketComp(null);
    setLiveQueueItem(null);
    setStatusMsg("Logged out successfully");
  }

  // Phase 1: Full History & Receipts
  const [patientId, setPatientId] = useState<string>("");
  const [fullHistory, setFullHistory] = useState<{
    patient: { patient_id: string; uhid: string; full_name: string; mobile_number: string; gender: string; has_abha: boolean; has_kyc_hash: boolean };
    total_visits: number;
    visits: Array<{
      visit_id: string;
      clinic_id: string;
      visit_date: string;
      receipt_number: string;
      fee_amount_inr: number;
      token_number: number | null;
      status: string;
      vitals: Record<string, any>;
      workup: Record<string, any>;
      prescription: any;
      created_at: string;
    }>;
  } | null>(null);
  const [receipts, setReceipts] = useState<{
    patient_id: string;
    patient_name: string;
    total_receipts: number;
    limit: number;
    offset: number;
    receipts: Array<{
      visit_id: string;
      clinic_id: string;
      visit_date: string;
      receipt_number: string;
      fee_amount_inr: number;
      status: string;
      created_at: string;
    }>;
  } | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [receiptsLoading, setReceiptsLoading] = useState(false);
  const [exportLoading, setExportLoading] = useState(false);

  // Phase 2: WebSocket for real-time queue updates
  const [wsConnected, setWsConnected] = useState(false);
  const [queuePosition, setQueuePosition] = useState<number | null>(null);
  const [queueTotal, setQueueTotal] = useState(0);
  const [currentlyServingToken, setCurrentlyServingToken] = useState<number | null>(null);
  const wsRef = useRef<WebSocket | null>(null);

  const connectQueueWebSocket = useCallback((clinicId: string, patientId: string | null, retryCount = 0) => {
    // Close existing connection before opening a new one
    if (wsRef.current) {
      wsRef.current.close();
      wsRef.current = null;
    }
    const baseUrl = (process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000").replace("http", "ws");
    const wsUrl = patientId
      ? `${baseUrl}/ws/queue/${encodeURIComponent(clinicId)}/patient?patient_id=${encodeURIComponent(patientId)}`
      : `${baseUrl}/ws/queue/${encodeURIComponent(clinicId)}/patient`;
    const ws = new WebSocket(wsUrl);
    wsRef.current = ws;

    ws.onopen = () => {
      setWsConnected(true);
      console.log("Patient queue WebSocket connected");
    };

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "queue_state") {
          // Patient-specific queue state
          if (msg.data && msg.data.length > 0) {
            const visit = msg.data[0];
            setLiveQueueItem({
              visit_id: visit.visit_id,
              token_number: visit.token_number,
              status: visit.status,
              receipt_number: visit.receipt_number,
              patient_name: visit.patient_name,
              queue_position: visit.queue_position,
              queue_total: visit.queue_total,
              currently_serving_token: msg.currently_serving_token ?? null,
            });
            setQueuePosition(visit.queue_position || null);
            setQueueTotal(visit.queue_total || 0);
            setCurrentlyServingToken(msg.currently_serving_token || null);
          }
          if (msg.patient_name) {
            // Patient name from server
          }
        } else if (msg.type === "queue_update") {
          // Queue update - refresh position via WebSocket data if available
          if (msg.data && msg.data.length > 0) {
            const visit = msg.data[0];
            setLiveQueueItem({
              visit_id: visit.visit_id,
              token_number: visit.token_number,
              status: visit.status,
              receipt_number: visit.receipt_number,
              patient_name: visit.patient_name,
              queue_position: visit.queue_position,
              queue_total: visit.queue_total,
              currently_serving_token: msg.currently_serving_token ?? null,
            });
            setQueuePosition(visit.queue_position || null);
            setQueueTotal(visit.queue_total || 0);
            setCurrentlyServingToken(msg.currently_serving_token || null);
          }
        }
      } catch (e) {
        console.warn("WS message parse error:", e);
      }
    };

    ws.onclose = () => {
      setWsConnected(false);
      console.log("Patient queue WebSocket disconnected");
      // Exponential backoff reconnection: 2s, 4s, 8s, 16s, 30s (max)
      const delay = Math.min(2000 * Math.pow(2, retryCount), 30000);
      console.log(`Reconnecting in ${delay}ms (attempt ${retryCount + 1})...`);
      setTimeout(() => connectQueueWebSocket(clinicId, patientId, retryCount + 1), delay);
    };

    ws.onerror = (err) => {
      console.warn("Patient queue WebSocket error:", err);
    };
  }, []);

  // Auto-connect when clinicId and patientSession are available
  useEffect(() => {
    if (clinicId && patientSession?.patient_id) {
      connectQueueWebSocket(clinicId, patientSession.patient_id);
    }
    return () => {
      wsRef.current?.close();
    };
  }, [clinicId, patientSession?.patient_id, connectQueueWebSocket]);

  async function refreshLiveQueue(targetClinic: string, targetPatientId: string) {
    try {
      const qData = await patientApiFetch<{
        items?: Array<{
          token_number?: number | null;
          status?: string;
          receipt_number?: string;
          clinic_id?: string;
          queue_position?: number;
          queue_total?: number;
        }>;
      }>(`/queue/${encodeURIComponent(targetClinic.trim() || "CLINIC-01")}`);
      const items = qData.items || [];
      const match = items[0] || null;
      if (match) {
        setLiveQueueItem({
          visit_id: "",
          token_number: match.token_number ?? null,
          status: match.status ?? "",
          receipt_number: match.receipt_number ?? "",
          patient_name: "",
          queue_position: match.queue_position ?? null,
          queue_total: match.queue_total ?? 0,
          currently_serving_token: null,
        });
        setQueuePosition(match.queue_position ?? null);
        setQueueTotal(match.queue_total ?? 0);
      }
    } catch {
      setLiveQueueItem(null);
    }
  }

  function handlePrintPdf() {
    window.print();
  }

  async function handleShareSummary() {
    const selectedRx = records.find((r) => r.prescription_id === selectedRxId);
    const patientMobile = fullHistory?.patient?.mobile_number || patientSession?.patient_name || "Patient";
    const lines = [
      `ArogyaSync Patient Summary (${patientMobile})`,
      liveQueueItem
        ? `Queue: Token #${liveQueueItem.token_number ?? "Pending"} | Status: ${liveQueueItem.status ?? "N/A"} | Receipt: ${liveQueueItem.receipt_number ?? "N/A"}`
        : `Clinic: ${clinicId}`,
      selectedRx ? `Latest Rx: ${selectedRx.prescription_id} (Signed: ${selectedRx.signed_at})` : "",
      `Confirmed Treatment Days: ${confirmedDays} days`,
      basketComp && basketComp.items && basketComp.items.length > 0
        ? `Compared Items: ${basketComp.items.length} medicines (Confirmed Days: ${confirmedDays})`
        : "",
    ].filter(Boolean);
    const text = lines.join("\n");
    try {
      if (navigator.share) {
        await navigator.share({ title: "ArogyaSync Rx & Queue Summary", text });
        setStatusMsg("Shared patient summary.");
        return;
      }
    } catch {
      // Fall back to clipboard
    }
    if (navigator.clipboard) {
      await navigator.clipboard.writeText(text);
      setStatusMsg("Copied patient summary to clipboard for sharing.");
    }
  }

  async function loadRxDetails(rxId: string, sourceRecords: RxRecord[] = records) {
    if (!rxId) return;
    setSelectedRxId(rxId);
    setErrorMsg("");
    const rxSummary = sourceRecords.find((r) => r.prescription_id === rxId);
    try {
      const [rawBilingual, basket] = await Promise.all([
        patientApiFetch<RawBilingualPayload>(`/prescriptions/${encodeURIComponent(rxId)}/bilingual-fhir`),
        patientApiFetch<RxBasketComparison>(`/prescriptions/${encodeURIComponent(rxId)}/basket-compare`),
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

  async function handleLoadSplitOrder(rxId: string) {
    if (splitOrderLoading === rxId) return;
    setSplitOrderLoading(rxId);
    setErrorMsg("");
    try {
      const data = await patientApiFetch<SplitOrderResponse>(
        `/prescriptions/${encodeURIComponent(rxId)}/split-order?local_bridge_days=${localPharmacyDays}`
      );
      setSplitOrder(data);
      setStatusMsg(`Loaded split-order optimization for ${rxId}`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load split-order optimization");
    } finally {
      setSplitOrderLoading(null);
    }
  }

  // Auto re-fetch split-order when localPharmacyDays or confirmedDays change
  useEffect(() => {
    if (selectedRxId && splitOrder && !splitOrderLoading) {
      handleLoadSplitOrder(selectedRxId);
    }
  }, [localPharmacyDays, confirmedDays, selectedRxId, splitOrder]);

  // Phase 1: Fetch full patient history (all visits, no 6M limit)
  async function handleLoadFullHistory(patientIdParam: string) {
    if (historyLoading) return;
    setHistoryLoading(true);
    setErrorMsg("");
    try {
      const data = await patientApiFetch<{
        patient: { patient_id: string; uhid: string; full_name: string; mobile_number: string; gender: string; has_abha: boolean; has_kyc_hash: boolean };
        total_visits: number;
        visits: Array<{
          visit_id: string;
          clinic_id: string;
          visit_date: string;
          receipt_number: string;
          fee_amount_inr: number;
          token_number: number | null;
          status: string;
          vitals: Record<string, any>;
          workup: Record<string, any>;
          prescription: any;
          created_at: string;
        }>;
      }>(`/v3/patients/${encodeURIComponent(patientIdParam)}/history-full`);
      setFullHistory(data);
      setPatientId(data.patient.patient_id);
      setStatusMsg(`Loaded full history: ${data.total_visits} visit(s)`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load full history");
    } finally {
      setHistoryLoading(false);
    }
  }

  // Phase 1: Fetch paginated receipts
  async function handleLoadReceipts(patientIdParam: string, offset = 0, limit = 50) {
    if (receiptsLoading) return;
    setReceiptsLoading(true);
    setErrorMsg("");
    try {
      const data = await patientApiFetch<{
        patient_id: string;
        patient_name: string;
        total_receipts: number;
        limit: number;
        offset: number;
        receipts: Array<{
          visit_id: string;
          clinic_id: string;
          visit_date: string;
          receipt_number: string;
          fee_amount_inr: number;
          status: string;
          created_at: string;
        }>;
      }>(`/v3/patients/${encodeURIComponent(patientIdParam)}/receipts?offset=${offset}&limit=${limit}`);
      setReceipts(data);
      setPatientId(data.patient_id);
      setStatusMsg(`Loaded ${data.receipts.length} of ${data.total_receipts} receipts`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load receipts");
    } finally {
      setReceiptsLoading(false);
    }
  }

  // Phase 1: Export all visit PDFs as ZIP
  async function handleExportAllPdfs(patientIdParam: string) {
    if (exportLoading) return;
    setExportLoading(true);
    setErrorMsg("");
    try {
      // Use direct fetch with patient token for file download
      const patientSession = getStoredPatientSession();
      if (!patientSession?.access_token) {
        throw new Error("Patient authentication required. Please sign in first.");
      }
      const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
      const response = await fetch(`${API_BASE}/v3/patients/${encodeURIComponent(patientIdParam)}/export-pdfs`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${patientSession.access_token}`,
        },
        body: JSON.stringify({ visit_ids: fullHistory?.visits.map((v) => v.visit_id) || [] }),
      });
      if (!response.ok) {
        const err = await response.json().catch(() => ({}));
        throw new Error(err.detail || "Export failed");
      }
      const blob = await response.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `patient_${receipts?.patient_name || "visits"}_history.zip`;
      document.body.appendChild(a);
      a.click();
      window.URL.revokeObjectURL(url);
      document.body.removeChild(a);
      setStatusMsg("Downloaded all visit summaries as ZIP");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to export PDFs");
    } finally {
      setExportLoading(false);
    }
  }

  // Auto-load full history and receipts when patientId is set (after lookup)
  useEffect(() => {
    if (patientId && !fullHistory) {
      handleLoadFullHistory(patientId);
    }
    if (patientId && !receipts) {
      handleLoadReceipts(patientId);
    }
  }, [patientId]);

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

        {loginError && (
          <div ref={loginErrorRef} tabIndex={-1} className="p-3 rounded-lg bg-red-50 border border-red-300 text-red-900 text-sm print:hidden" role="alert">
            {loginError}
          </div>
        )}

        {!patientSession ? (
          // Login Form
          <form onSubmit={handleLogin} className="bg-white p-5 rounded-xl border border-slate-200 shadow-sm flex flex-wrap gap-3 items-center print:hidden max-w-md">
            <div className="flex-1 min-w-[280px]">
              <label className="block text-sm font-medium text-slate-700 mb-1">Login ID (from receipt)</label>
              <input
                className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm"
                placeholder="e.g., PT-ABC123 or UHID or ABHA ID"
                value={loginId}
                onChange={(e) => setLoginId(e.target.value)}
                autoComplete="username"
                required
              />
            </div>
            <div className="flex-1 min-w-[280px]">
              <label className="block text-sm font-medium text-slate-700 mb-1">Passcode (6 digits)</label>
              <input
                type="password"
                className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm"
                placeholder="e.g., 123456"
                value={passcode}
                onChange={(e) => setPasscode(e.target.value)}
                autoComplete="current-password"
                maxLength={6}
                required
              />
            </div>
            <button
              type="submit"
              disabled={loginLoading}
              className="px-4 py-2 rounded-lg bg-blue-700 text-white text-sm font-medium hover:bg-blue-800 disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {loginLoading ? "Signing in..." : "Sign In"}
            </button>
          </form>
        ) : (
          // Patient Portal Content (after login)
          <>
            <div className="flex flex-wrap items-center justify-between gap-4 bg-white p-4 rounded-xl border border-slate-200 shadow-sm print:hidden">
              <div>
                <p className="text-sm text-slate-600">Signed in as <strong>{patientSession.patient_name}</strong> (ID: {patientSession.patient_id.slice(0, 8)}...)</p>
              </div>
              <button
                type="button"
                onClick={handleLogout}
                className="px-3 py-1.5 rounded-lg border border-slate-300 bg-slate-50 text-slate-800 text-sm font-medium hover:bg-slate-100"
              >
                Logout
              </button>
            </div>

            {statusMsg && (
              <div ref={statusRef} tabIndex={-1} className="p-3 rounded-lg bg-emerald-50 border border-emerald-300 text-emerald-900 text-sm print:hidden" role="status">
                {statusMsg}
              </div>
            )}
            {errorMsg && (
              <div ref={errorRef} tabIndex={-1} className="p-3 rounded-lg bg-red-50 border border-red-300 text-red-900 text-sm print:hidden" role="alert">
                {errorMsg}
              </div>
            )}
          </>
        )}

        {records.length > 0 && (
          <section className="bg-white p-4 rounded-xl border border-slate-200 shadow-sm flex flex-wrap items-center gap-2 print:hidden">
            <span className="text-xs font-semibold uppercase tracking-wide text-slate-500 mr-2">
              Recent Prescriptions:
            </span>
            {records.map((r) => (
              <div key={r.prescription_id} className="flex items-center gap-1">
                <button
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
                <button
                  type="button"
                  onClick={() => handleLoadSplitOrder(r.prescription_id)}
                  disabled={splitOrderLoading === r.prescription_id}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium border border-violet-300 bg-violet-50 text-violet-800 hover:bg-violet-100 disabled:opacity-50 disabled:cursor-not-allowed"
                  title="Optimize Split-Order"
                >
                  {splitOrderLoading === r.prescription_id ? "⏳" : "⚡ Split"}
                </button>
              </div>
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
            {(() => {
              const remainingDays = Math.max(0, confirmedDays - localPharmacyDays);
              const bridgeDays =
                remainingDays > 0 && localPharmacyDays < deliveryEtaDays
                  ? Math.min(remainingDays, deliveryEtaDays - localPharmacyDays)
                  : 0;
              const onlineDays = Math.max(0, remainingDays - bridgeDays);
              const baseDays = Math.max(1, confirmedDays);
              const scaleFactor = remainingDays / baseDays;

              // Safe access to basket totals (may be 0/null if items have no catalog match)
              const lowestTotal = basketComp.lowest_basket_total_inr ?? 0;
              const highestTotal = basketComp.highest_basket_total_inr ?? 0;
              const hasValidTotals = lowestTotal > 0 && highestTotal > 0;

              const allLocalEst = hasValidTotals
                ? Number((highestTotal * scaleFactor).toFixed(2))
                : null;
              const allOnlineEst = hasValidTotals
                ? Number((lowestTotal * scaleFactor).toFixed(2))
                : null;
              const bridgeEst = hasValidTotals
                ? Number(((highestTotal / baseDays) * bridgeDays).toFixed(2))
                : null;
              const onlineSplitEst = hasValidTotals
                ? Number(((lowestTotal / baseDays) * onlineDays).toFixed(2))
                : null;
              const smartSplitTotal = hasValidTotals && bridgeEst !== null && onlineSplitEst !== null
                ? Number((bridgeEst + onlineSplitEst).toFixed(2))
                : null;

              const fmt = (val: number | null) => (val !== null ? `${basketComp.currency} ${val.toFixed(2)}` : "—");

              return (
                <div className="space-y-2.5 text-sm bg-slate-50 p-3.5 rounded-lg border border-slate-200">
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-xs">
                    <div className="bg-white p-2.5 rounded border border-slate-200">
                      <div className="text-slate-500">Confirmed − Local Days</div>
                      <div className="font-semibold text-slate-900">
                        {confirmedDays}d − {localPharmacyDays}d = {remainingDays}d needed
                      </div>
                    </div>
                    <div className="bg-white p-2.5 rounded border border-slate-200">
                      <div className="text-slate-500">Smart ETA Split ({bridgeDays}d local + {onlineDays}d online)</div>
                      <div className="font-semibold text-emerald-800">{fmt(smartSplitTotal)}</div>
                    </div>
                    <div className="bg-white p-2.5 rounded border border-slate-200">
                      <div className="text-slate-500">All Online ({remainingDays}d) vs All Local ({remainingDays}d)</div>
                      <div className="font-semibold text-blue-900">
                        {fmt(allOnlineEst)} vs {fmt(allLocalEst)}
                      </div>
                    </div>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs text-slate-700">
                    <div>
                      Full Basket Lowest (Base): <strong>{basketComp.currency} {hasValidTotals ? lowestTotal.toFixed(2) : "—"}</strong>
                    </div>
                    <div>
                      Full Basket Highest (Base): <strong>{basketComp.currency} {hasValidTotals ? highestTotal.toFixed(2) : "—"}</strong>
                    </div>
                  </div>
                </div>
              );
            })()}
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

        {splitOrder && (
          <section className="bg-white p-6 rounded-xl border border-violet-200 shadow-sm space-y-4 print:hidden">
            <div className="flex items-center justify-between gap-2">
              <span className="font-semibold text-slate-900">
                Smart Split-Order Optimizer
              </span>
              <span className={`px-2 py-0.5 rounded text-xs font-medium ${
                splitOrder.recommended_strategy === "SPLIT_ORDER" ? "bg-violet-700 text-white" :
                splitOrder.recommended_strategy === "LOCAL_ONLY" ? "bg-emerald-700 text-white" :
                "bg-blue-700 text-white"
              }`}>
                {splitOrder.recommended_strategy}
              </span>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-4 gap-4">
              <div className="p-4 rounded-lg bg-white border border-slate-200">
                <div className="text-xs text-slate-500">Local Only Total</div>
                <div className="text-xl font-bold mt-1 text-slate-900">
                  ₹{splitOrder.total_local_only_inr}
                </div>
              </div>
              <div className="p-4 rounded-lg bg-white border border-slate-200">
                <div className="text-xs text-slate-500">Online Only Total</div>
                <div className="text-xl font-bold mt-1 text-blue-800">
                  ₹{splitOrder.total_online_only_inr}
                </div>
              </div>
              <div className="p-4 rounded-lg bg-white border border-slate-200">
                <div className="text-xs text-slate-500">Split-Order Total</div>
                <div className="text-xl font-bold mt-1 text-violet-800">
                  ₹{splitOrder.total_split_order_inr}
                </div>
              </div>
              <div className="p-4 rounded-lg bg-emerald-50 border border-emerald-200">
                <div className="text-xs text-emerald-800">Savings vs Best</div>
                <div className="text-xl font-bold text-emerald-700 mt-1">
                  ₹{Math.max(splitOrder.total_savings_vs_local_only_inr, splitOrder.total_savings_vs_online_only_inr)}
                </div>
              </div>
            </div>

            <div className="space-y-3">
              {splitOrder.items.map((item, idx) => (
                <div key={idx} className="border border-slate-200 rounded-lg p-4 space-y-3">
                  <div className="font-semibold text-sm">
                    {item.salt_composition} ({item.dosage_strength}) — Total Units: {item.total_required_units}
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-xs">
                    <div className="p-3 rounded bg-emerald-50 border border-emerald-200">
                      <div className="font-semibold text-emerald-900">Local Bridge ({item.best_local_platform})</div>
                      <div>Packs: {item.local_packs} × {item.local_packs > 0 ? Math.round(item.local_bridge_units / item.local_packs) : 0} units = {item.local_bridge_units} units</div>
                      <div className="font-mono mt-1 text-slate-900">₹{item.local_total_inr}</div>
                    </div>
                    <div className="p-3 rounded bg-blue-50 border border-blue-200">
                      <div className="font-semibold text-blue-900">Online ({item.best_online_platform})</div>
                      <div>Packs: {item.online_packs} × {item.online_packs > 0 ? Math.round(item.online_units / item.online_packs) : 0} units = {item.online_units} units</div>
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

        {/* Phase 1: Full Patient History */}
        {fullHistory && (
          <section className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm space-y-4 print:hidden">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-lg font-bold">Complete Visit History ({fullHistory.total_visits} visits)</h2>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => handleExportAllPdfs(patientId)}
                  disabled={exportLoading}
                  className="px-3 py-1.5 rounded-lg bg-emerald-700 text-white text-xs font-medium hover:bg-emerald-800 disabled:opacity-50"
                >
                  {exportLoading ? "⏳ Exporting..." : "📦 Download All as ZIP"}
                </button>
                <button
                  type="button"
                  onClick={() => handleLoadReceipts(patientId, 0, 50)}
                  disabled={receiptsLoading}
                  className="px-3 py-1.5 rounded-lg border border-slate-300 bg-slate-50 text-slate-800 text-xs font-medium hover:bg-slate-100 disabled:opacity-50"
                >
                  {receiptsLoading ? "⏳" : "📋 Receipts"}
                </button>
              </div>
            </div>
            <div className="space-y-3 max-h-96 overflow-y-auto">
              {fullHistory.visits.map((visit, idx) => (
                <div key={idx} className="border border-slate-200 rounded-lg p-4 space-y-3">
                  <div className="flex flex-wrap justify-between gap-2 items-center">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-xs bg-slate-100 px-2 py-0.5 rounded">
                        {visit.visit_date.split("T")[0]}
                      </span>
                      <span className="font-semibold text-sm">Visit #{idx + 1}</span>
                      <span className="font-mono text-xs text-slate-500">{visit.visit_id.slice(0, 8)}...</span>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className={`px-2 py-0.5 rounded text-xs font-medium ${
                        visit.status === "RX_SIGNED" ? "bg-emerald-100 text-emerald-800" :
                        visit.status === "DISPENSED" ? "bg-blue-100 text-blue-800" :
                        visit.status === "VITALS_RECORDED" ? "bg-amber-100 text-amber-800" :
                        visit.status === "WORKUP_IN_PROGRESS" ? "bg-violet-100 text-violet-800" :
                        visit.status === "READY_FOR_DOCTOR" ? "bg-indigo-100 text-indigo-800" :
                        visit.status === "IN_CONSULTATION" ? "bg-red-100 text-red-800" :
                        "bg-slate-100 text-slate-800"
                      }`}>
                        {visit.status}
                      </span>
                      <span className="text-xs text-slate-500">Receipt: {visit.receipt_number}</span>
                      <span className="text-xs text-slate-500">₹{visit.fee_amount_inr.toFixed(2)}</span>
                    </div>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs text-slate-700">
                    <div className="bg-slate-50 p-2 rounded border border-slate-100">
                      <div className="text-slate-500">Vitals</div>
                      <div className="font-mono">
                        {visit.vitals.bp_systolic ? `${visit.vitals.bp_systolic}/${visit.vitals.bp_diastolic} mmHg` : "—"}
                        {visit.vitals.pulse_bpm ? ` • ${visit.vitals.pulse_bpm} bpm` : ""}
                        {visit.vitals.spo2_percent ? ` • SpO₂ ${visit.vitals.spo2_percent}%` : ""}
                        {visit.vitals.bmi ? ` • BMI ${visit.vitals.bmi}` : ""}
                      </div>
                    </div>
                    <div className="bg-slate-50 p-2 rounded border border-slate-100">
                      <div className="text-slate-500">Work-up</div>
                      <div className="font-mono truncate">
                        {visit.workup.chief_complaint || "—"}
                      </div>
                    </div>
                    <div className="bg-slate-50 p-2 rounded border border-slate-100">
                      <div className="text-slate-500">Prescription</div>
                      <div className="font-mono">
                        {visit.prescription ? `${visit.prescription.items?.length || 0} medicine(s) • ${visit.prescription.is_within_6m ? "Valid (<6M)" : "Expired (>6M)"}` : "None"}
                      </div>
                    </div>
                  </div>

                  {visit.prescription && (
                    <div className="border-t border-slate-100 pt-3">
                      <div className="font-semibold text-xs text-slate-700">Medicines:</div>
                      <div className="flex flex-wrap gap-2 mt-1">
                        {visit.prescription.items.slice(0, 5).map((item: any, i: number) => (
                          <span key={i} className="px-2 py-0.5 bg-blue-50 border border-blue-100 rounded text-xs text-blue-800">
                            {item.brand_name} ({item.salt_composition} {item.dosage_strength}) × {item.duration_days}d
                          </span>
                        ))}
                        {visit.prescription.items.length > 5 && (
                          <span className="px-2 py-0.5 bg-slate-100 border border-slate-200 rounded text-xs text-slate-600">
                            +{visit.prescription.items.length - 5} more
                          </span>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              ))}
            </div>
          </section>
        )}

        {/* Phase 1: Receipts List */}
        {receipts && (
          <section className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm space-y-4 print:hidden">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-lg font-bold">Receipts ({receipts.total_receipts} total)</h2>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => handleExportAllPdfs(patientId)}
                  disabled={exportLoading}
                  className="px-3 py-1.5 rounded-lg bg-emerald-700 text-white text-xs font-medium hover:bg-emerald-800 disabled:opacity-50"
                >
                  {exportLoading ? "⏳ Exporting..." : "📦 Download All as ZIP"}
                </button>
                <button
                  type="button"
                  onClick={() => handleLoadFullHistory(patientId)}
                  disabled={historyLoading}
                  className="px-3 py-1.5 rounded-lg border border-slate-300 bg-slate-50 text-slate-800 text-xs font-medium hover:bg-slate-100 disabled:opacity-50"
                >
                  {historyLoading ? "⏳" : "📖 Full History"}
                </button>
              </div>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="bg-slate-50 border-b border-slate-200">
                    <th className="text-left p-2 font-semibold text-slate-700">Date</th>
                    <th className="text-left p-2 font-semibold text-slate-700">Receipt #</th>
                    <th className="text-left p-2 font-semibold text-slate-700">Clinic</th>
                    <th className="text-left p-2 font-semibold text-slate-700">Fee (₹)</th>
                    <th className="text-left p-2 font-semibold text-slate-700">Status</th>
                    <th className="text-left p-2 font-semibold text-slate-700">Visit ID</th>
                  </tr>
                </thead>
                <tbody>
                  {receipts.receipts.map((r, idx) => (
                    <tr key={idx} className="border-b border-slate-100 hover:bg-slate-50">
                      <td className="p-2 font-mono text-xs">{r.visit_date.split("T")[0]}</td>
                      <td className="p-2 font-semibold">{r.receipt_number}</td>
                      <td className="p-2 text-slate-600">{r.clinic_id}</td>
                      <td className="p-2 text-slate-700">{r.fee_amount_inr.toFixed(2)}</td>
                      <td className="p-2">
                        <span className={`px-2 py-0.5 rounded text-xs font-medium ${
                          r.status === "RX_SIGNED" ? "bg-emerald-100 text-emerald-800" :
                          r.status === "DISPENSED" ? "bg-blue-100 text-blue-800" :
                          r.status === "VITALS_RECORDED" ? "bg-amber-100 text-amber-800" :
                          r.status === "WORKUP_IN_PROGRESS" ? "bg-violet-100 text-violet-800" :
                          r.status === "READY_FOR_DOCTOR" ? "bg-indigo-100 text-indigo-800" :
                          r.status === "IN_CONSULTATION" ? "bg-red-100 text-red-800" :
                          "bg-slate-100 text-slate-800"
                        }`}>
                          {r.status}
                        </span>
                      </td>
                      <td className="p-2 font-mono text-xs text-slate-500">{r.visit_id.slice(0, 8)}...</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {receipts.total_receipts > receipts.limit && (
              <div className="flex justify-center gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => handleLoadReceipts(patientId, Math.max(0, (receipts.offset || 0) - receipts.limit), receipts.limit)}
                  disabled={receipts.offset === 0 || receiptsLoading}
                  className="px-3 py-1.5 rounded-lg border border-slate-300 bg-white text-slate-800 text-xs font-medium hover:bg-slate-100 disabled:opacity-50"
                >
                  ← Previous
                </button>
                <span className="px-3 py-1.5 text-xs text-slate-600 flex items-center">
                  Page {Math.floor((receipts.offset || 0) / receipts.limit) + 1} of {Math.ceil(receipts.total_receipts / receipts.limit)}
                </span>
                <button
                  type="button"
                  onClick={() => handleLoadReceipts(patientId, (receipts.offset || 0) + receipts.limit, receipts.limit)}
                  disabled={(receipts.offset || 0) + receipts.limit >= receipts.total_receipts || receiptsLoading}
                  className="px-3 py-1.5 rounded-lg border border-slate-300 bg-white text-slate-800 text-xs font-medium hover:bg-slate-100 disabled:opacity-50"
                >
                  Next →
                </button>
              </div>
            )}
          </section>
        )}

      </div>
      <section className="mt-6 rounded-xl border border-slate-200 bg-white p-5 shadow-sm print:shadow-none">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
          <div>
            <h2 className="text-base font-semibold text-slate-900">
              Live Queue, Confirmed Days &amp; PDF Summary
            </h2>
            <p className="text-xs text-slate-600">
              Track your current OPD queue token, compare prescribed vs. confirmed days with online delivery arrival days, and print or share a PDF summary.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 print:hidden">
            <button
              type="button"
              onClick={handlePrintPdf}
              className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
            >
              Download / Print PDF
            </button>
            <button
              type="button"
              onClick={handleShareSummary}
              className="rounded-lg border border-slate-300 bg-slate-50 px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-100"
            >
              Share Summary
            </button>
          </div>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-3">
          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="flex items-center justify-between">
              <div className="text-xs font-medium uppercase text-slate-500">Live Queue Status</div>
              <span
                className={`inline-flex items-center gap-1 text-[10px] font-mono px-1.5 py-0.5 rounded ${
                  wsConnected
                    ? "bg-green-100 text-green-700"
                    : "bg-red-100 text-red-700"
                }`}
              >
                {wsConnected ? "● WS" : "● WS"}
              </span>
            </div>
            <div className="mt-1 text-sm font-semibold text-slate-900">
              {liveQueueItem
                ? `Token #${liveQueueItem.token_number ?? "Pending"} — ${liveQueueItem.status ?? "IN_QUEUE"}`
                : patientSession
                ? `No active visit at ${clinicId}`
                : `Clinic ${clinicId} — Sign in to see queue status`}
            </div>
            <div className="mt-1 text-xs text-slate-600 space-y-1">
              {liveQueueItem?.receipt_number && (
                <div>Receipt: <span className="font-mono">{liveQueueItem.receipt_number}</span></div>
              )}
              {liveQueueItem?.queue_position && liveQueueItem?.queue_total && (
                <div className="font-mono text-slate-700">
                  Position: {liveQueueItem.queue_position}/{liveQueueItem.queue_total}
                </div>
              )}
              {currentlyServingToken && (
                <div className="text-amber-700 font-medium">
                  Currently Serving: Token #{currentlyServingToken}
                </div>
              )}
              {!liveQueueItem && patientSession && (
                <div className="text-slate-500">No active visit found for this clinic today.</div>
              )}
            </div>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <label className="block text-xs font-medium uppercase text-slate-500">
              Patient Confirmed Days
            </label>
            <div className="mt-1 flex items-center gap-2">
              <input
                type="number"
                min={1}
                max={180}
                value={confirmedDays}
                onChange={(e) => setConfirmedDays(Math.max(1, Number(e.target.value) || 1))}
                className="w-24 rounded border border-slate-300 bg-white px-2 py-1 text-sm"
              />
              <span className="text-xs text-slate-600">
                days vs. doctor&apos;s prescribed days
              </span>
            </div>
            <div className="mt-2.5 grid grid-cols-2 gap-2 text-xs">
              <label className="space-y-1">
                <span className="block text-[11px] font-medium text-slate-600">Local Pharmacy Days</span>
                <input
                  type="number"
                  min={0}
                  max={180}
                  value={localPharmacyDays}
                  onChange={(e) => setLocalPharmacyDays(Math.max(0, Number(e.target.value) || 0))}
                  className="w-full rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                />
              </label>
              <label className="space-y-1">
                <span className="block text-[11px] font-medium text-slate-600">Online ETA (Days)</span>
                <input
                  type="number"
                  min={0}
                  max={30}
                  value={deliveryEtaDays}
                  onChange={(e) => setDeliveryEtaDays(Math.max(0, Number(e.target.value) || 0))}
                  className="w-full rounded border border-slate-300 bg-white px-2 py-1 text-xs"
                />
              </label>
            </div>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-xs font-medium uppercase text-slate-500">Clinic ID</div>
            <input
              type="text"
              value={clinicId}
              onChange={(e) => setClinicId(e.target.value)}
              className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1 text-sm"
              placeholder="CLINIC-01"
            />
          </div>
        </div>
      </section>
    </main>
  );
}


export default function PatientPortalPageWrapper() {
  return <PatientPortalPage />;
}
