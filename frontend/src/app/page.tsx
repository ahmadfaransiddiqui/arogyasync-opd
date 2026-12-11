"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  apiFetch,
  AuthSession,
  clearSession,
  fetchVerifiedSession,
  loginWithCredentials,
  StaffRole,
} from "@/lib/api";

type WorkspaceTab =
  | "RECEPTION"
  | "NURSE"
  | "WORKUP_DOC"
  | "MAIN_DOC"
  | "PHARMACIST"
  | "PRICE_COMPARATOR"
  | "STAFF_ADMIN";

interface QueueItem {
  visit_id: string;
  prescription_id?: string | null;
  token_number: number | null;
  receipt_number: string;
  status: string;
  patient_name: string;
  uhid: string;
  mobile_number?: string;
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

interface ManagedStaffSummary {
  username: string;
  full_name: string;
  role: StaffRole;
  clinic_id: string;
  is_active: boolean;
  updated_at: string;
}

const ROLE_TO_DEFAULT_TAB: Record<StaffRole, WorkspaceTab> = {
  RECEPTION: "RECEPTION",
  NURSE: "NURSE",
  WORKUP_DOC: "WORKUP_DOC",
  MAIN_DOC: "MAIN_DOC",
  PHARMACIST: "PHARMACIST",
  ADMIN: "STAFF_ADMIN",
};

function isTabAllowedForRole(role: StaffRole, tab: WorkspaceTab): boolean {
  if (role === "ADMIN") return true;
  if (tab === "STAFF_ADMIN") return false;
  if (tab === "PRICE_COMPARATOR") {
    return role === "PHARMACIST";
  }
  return role === tab;
}

type DoctorHistoryPayload = {
  patient?: { full_name?: string; uhid?: string; mobile_number?: string; has_abha?: boolean };
  current_visit?: {
    visit_id: string;
    visit_date: string;
    receipt_number: string;
    token_number: number | null;
    status: string;
    chief_complaint?: string | null;
    known_allergies?: string | null;
    prescription?: { diagnosis_text: string; signed_at: string; items_count?: number } | null;
  } | null;
  past_visits?: Array<{
    visit_id: string;
    visit_date: string;
    receipt_number: string;
    status: string;
    diagnosis_text?: string | null;
    prescription?: { diagnosis_text: string; signed_at: string; items_count?: number } | null;
  }>;
} | null;

export default function HomePage() {
  const [authChecking, setAuthChecking] = useState(true);
  const [doctorHistory, setDoctorHistory] = useState<DoctorHistoryPayload>(null);
  const [pharmAbhaKey, setPharmAbhaKey] = useState("");
  const [pharmReorderDays, setPharmReorderDays] = useState<number>(7);
  const [session, setSession] = useState<AuthSession | null>(null);
  const [loginUsername, setLoginUsername] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [loginError, setLoginError] = useState("");
  const [signingIn, setSigningIn] = useState(false);

  const [activeTab, setActiveTab] = useState<WorkspaceTab>("RECEPTION");
  const [clinicId, setClinicId] = useState("CLINIC-01");
  const [selectedVisitId, setSelectedVisitId] = useState<string>("");
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [queueFilter, setQueueFilter] = useState<string>("");
  const [latestPerUhid, setLatestPerUhid] = useState<boolean>(true);
  const [feedback, setFeedback] = useState<string>("");
  const [errorMsg, setErrorMsg] = useState<string>("");
  const feedbackRef = React.useRef<HTMLDivElement | null>(null);
  const errorRef = React.useRef<HTMLDivElement | null>(null);
  const [bannerFocusTick, setBannerFocusTick] = useState<number>(0);

  // Phase 2: WebSocket for real-time queue updates
  const [wsConnected, setWsConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);

  useEffect(() => {
    if (!feedback) return;
    feedbackRef.current?.focus({ preventScroll: true });
    const timer = window.setTimeout(() => setFeedback(""), 4500);
    const onFocusIn = (ev: FocusEvent) => {
      if (feedbackRef.current && !feedbackRef.current.contains(ev.target as Node)) {
        setFeedback("");
      }
    };
    window.addEventListener("focusin", onFocusIn);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("focusin", onFocusIn);
    };
  }, [feedback, bannerFocusTick]);

  useEffect(() => {
    if (!errorMsg) return;
    errorRef.current?.focus({ preventScroll: true });
    const timer = window.setTimeout(() => setErrorMsg(""), 4500);
    const onFocusIn = (ev: FocusEvent) => {
      if (errorRef.current && !errorRef.current.contains(ev.target as Node)) {
        setErrorMsg("");
      }
    };
    window.addEventListener("focusin", onFocusIn);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("focusin", onFocusIn);
    };
  }, [errorMsg, bannerFocusTick]);

  const [uhid, setUhid] = useState("UHID-2001");
  const [fullName, setFullName] = useState("Rohan Sharma");
  const [mobileNumber, setMobileNumber] = useState("9876543210");
  const [gender, setGender] = useState("Male");
  const [receiptNumber, setReceiptNumber] = useState("");
  const [feeInr, setFeeInr] = useState("500");

  const [bpSys, setBpSys] = useState("120");
  const [bpDia, setBpDia] = useState("80");
  const [pulse, setPulse] = useState("78");
  const [spo2, setSpo2] = useState("99");
  const [heightCm, setHeightCm] = useState("170");
  const [weightKg, setWeightKg] = useState("70");

  const [complaint, setComplaint] = useState("Fever and throat pain for 2 days");
  const [allergies, setAllergies] = useState("None");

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
  const [priceComparison, setPriceComparison] = useState<any>(null);
  const [bilingualPreview, setBilingualPreview] = useState<string>("");

  const [lookupMobile, setLookupMobile] = useState("9876543210");
  const [rxRecords, setRxRecords] = useState<RxRecord[]>([]);

  const [compSalt, setCompSalt] = useState("Paracetamol");
  const [compStrength, setCompStrength] = useState("650 mg");
  const [compQty, setCompQty] = useState("15");
  const [basketResult, setBasketResult] = useState<BasketCompareResponse | null>(null);

  // Split-Order Optimizer state
  const [splitOrderBridgeDays, setSplitOrderBridgeDays] = useState(2);
  const [splitOrderConfirmedDays, setSplitOrderConfirmedDays] = useState<number | null>(null);
  const [splitOrderResult, setSplitOrderResult] = useState<SplitOrderResponse | null>(null);
  const [splitOrderLoading, setSplitOrderLoading] = useState(false);

  const [staffUsername, setStaffUsername] = useState("");
  const [staffFullName, setStaffFullName] = useState("");
  const [staffRole, setStaffRole] = useState<StaffRole>("RECEPTION");
  const [staffClinicId, setStaffClinicId] = useState("CLINIC-01");
  const [staffPassword, setStaffPassword] = useState("");
  const [deactivateUsername, setDeactivateUsername] = useState("");
  const [managedStaff, setManagedStaff] = useState<ManagedStaffSummary[]>([]);
  const [submittingStaff, setSubmittingStaff] = useState(false);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const verified = await fetchVerifiedSession();
        if (!active) return;
        setSession(verified);
        if (verified) {
          setActiveTab(ROLE_TO_DEFAULT_TAB[verified.role]);
          if (verified.clinic_id) {
            setClinicId(verified.clinic_id);
            setStaffClinicId(verified.clinic_id);
          }
        }
      } finally {
        if (active) setAuthChecking(false);
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  const loadQueue = useCallback(async () => {
    if (!session) return;
    try {
      const data = await apiFetch<{ queue: QueueItem[] }>(
        `/queue/${encodeURIComponent(clinicId)}`
      );
      setQueue(data.queue);
      if (data.queue.length > 0 && !selectedVisitId) {
        setSelectedVisitId(data.queue[0].visit_id);
      }
    } catch (err) {
      if (err instanceof Error && err.message.toLowerCase().includes("session")) {
        setSession(null);
      }
    }
  }, [session, clinicId, selectedVisitId]);

  // Phase 2: WebSocket connection for real-time queue updates
  const connectQueueWebSocket = useCallback((targetClinic: string, retryCount = 0) => {
    // Close existing connection before opening a new one
    if (wsRef.current) {
      wsRef.current.close();
      wsRef.current = null;
    }
    const wsUrl = (process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000").replace("http", "ws") + `/ws/queue/${encodeURIComponent(targetClinic)}/staff`;
    const ws = new WebSocket(wsUrl);
    wsRef.current = ws;

    ws.onopen = () => {
      setWsConnected(true);
      console.log("Staff queue WebSocket connected");
    };

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "queue_state" || msg.type === "queue_update") {
          // Queue state/update received - refresh local queue
          loadQueue();
        }
      } catch (e) {
        console.error("WS message parse error:", e);
      }
    };

    ws.onclose = () => {
      setWsConnected(false);
      console.log("Staff queue WebSocket disconnected");
      // Exponential backoff reconnection: 2s, 4s, 8s, 16s, 30s (max)
      const delay = Math.min(2000 * Math.pow(2, retryCount), 30000);
      console.log(`Reconnecting in ${delay}ms (attempt ${retryCount + 1})...`);
      setTimeout(() => connectQueueWebSocket(targetClinic, retryCount + 1), delay);
    };

    ws.onerror = (err) => {
      console.warn("Staff queue WebSocket error:", err);
    };
  }, [loadQueue]);

  useEffect(() => {
    if (session) {
      loadQueue();
      // Connect WebSocket for real-time updates
      connectQueueWebSocket(clinicId);
    }
    return () => {
      wsRef.current?.close();
    };
  }, [session, loadQueue, clinicId, connectQueueWebSocket]);

  async function handleLoginSubmit(e: React.FormEvent) {
    e.preventDefault();
    setLoginError("");
    setSigningIn(true);
    try {
      const authenticated = await loginWithCredentials(loginUsername, loginPassword);
      setSession(authenticated);
      setActiveTab(ROLE_TO_DEFAULT_TAB[authenticated.role]);
      if (authenticated.clinic_id) {
        setClinicId(authenticated.clinic_id);
        setStaffClinicId(authenticated.clinic_id);
      }
      setLoginPassword("");
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      setSigningIn(false);
    }
  }

  function handleSignOut() {
    clearSession();
    setSession(null);
    setQueue([]);
    setSelectedVisitId("");
    setFeedback("");
    setErrorMsg("");
  }

  function clearAlerts() {
    setFeedback("");
    setErrorMsg("");
  }

  async function handleCreateStaff(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    if (!session || session.role !== "ADMIN") {
      return setErrorMsg("Only an authenticated ADMIN account can create staff accounts.");
    }
    const cleanUsername = staffUsername.trim();
    const cleanFullName = staffFullName.trim();
    const cleanClinicId = staffClinicId.trim() || clinicId;
    if (!cleanUsername || !cleanFullName || !staffPassword) {
      return setErrorMsg("Username, full name, and password are required.");
    }

    setSubmittingStaff(true);
    try {
      const res = await apiFetch<{
        username?: string;
        full_name?: string;
        role?: StaffRole;
        clinic_id?: string;
        is_active?: boolean;
      }>("/auth/staff", {
        method: "POST",
        body: JSON.stringify({
          username: cleanUsername,
          full_name: cleanFullName,
          role: staffRole,
          clinic_id: cleanClinicId,
          password: staffPassword,
          is_active: true,
        }),
      });

      const record: ManagedStaffSummary = {
        username: res.username || cleanUsername,
        full_name: res.full_name || cleanFullName,
        role: res.role || staffRole,
        clinic_id: res.clinic_id || cleanClinicId,
        is_active: res.is_active !== false,
        updated_at: new Date().toLocaleTimeString(),
      };
      setManagedStaff((prev) => [
        record,
        ...prev.filter((item) => item.username !== record.username),
      ]);
      setDeactivateUsername(record.username);
      setStaffUsername("");
      setStaffFullName("");
      setStaffPassword("");
      setFeedback(
        `Created active ${record.role} account "${record.username}" for ${record.clinic_id}.`
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to create staff account");
    } finally {
      setSubmittingStaff(false);
    }
  }

  async function handleDeactivateStaff(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    if (!session || session.role !== "ADMIN") {
      return setErrorMsg("Only an authenticated ADMIN account can deactivate staff accounts.");
    }
    const targetUsername = deactivateUsername.trim();
    if (!targetUsername) {
      return setErrorMsg("Enter a staff username to deactivate.");
    }
    if (targetUsername === session.username) {
      return setErrorMsg("Cannot deactivate the currently signed-in admin account.");
    }

    setSubmittingStaff(true);
    try {
      try {
        await apiFetch("/auth/staff", {
          method: "PATCH",
          body: JSON.stringify({ username: targetUsername, is_active: false }),
        });
      } catch {
        await apiFetch(`/auth/staff/${encodeURIComponent(targetUsername)}/deactivate`, {
          method: "POST",
        });
      }

      setManagedStaff((prev) =>
        prev.map((item) =>
          item.username === targetUsername
            ? { ...item, is_active: false, updated_at: new Date().toLocaleTimeString() }
            : item
        )
      );
      setFeedback(`Deactivated staff account "${targetUsername}".`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to deactivate staff account");
    } finally {
      setSubmittingStaff(false);
    }
  }

  function handleGenerateNewUhid() {
    const now = new Date();
    const ymd = [
      now.getFullYear(),
      String(now.getMonth() + 1).padStart(2, "0"),
      String(now.getDate()).padStart(2, "0"),
    ].join("");
    const suffix = String(Math.floor(1000 + Math.random() * 9000));
    setUhid(`UHID-${ymd}-${suffix}`);
    setFullName("");
    setMobileNumber("");
    setFeedback(`Generated fresh UHID-${ymd}-${suffix} for a new patient.`);
  }

  function generateClientReceiptNo() {
    const rand = Math.random().toString(36).slice(2, 8).toUpperCase();
    return `RCPT-${rand}`;
  }

  async function handleReceptionSubmit(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    try {
      const res = await apiFetch<{ visit_id: string; receipt_number: string; status: string }>(
        "/reception/visits",
        {
          method: "POST",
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
      setFeedback(`Receipt ${res.receipt_number} created (${res.status})`);
      setReceiptNumber(
        generateClientReceiptNo()
      );
      await loadQueue();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to create visit");
    }
  }

  const parsedHeight = Number(heightCm);
  const parsedWeight = Number(weightKg);
  const computedBmi =
    parsedHeight > 0 && parsedWeight > 0
      ? (parsedWeight / ((parsedHeight / 100) ** 2)).toFixed(1)
      : "";

  async function handleNursingVitals(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    if (!selectedVisitId) return setErrorMsg("Select a visit from the queue first.");
    const currentItem = queue.find((q) => q.visit_id === selectedVisitId);
    const pastNursingStatuses = new Set([
      "VITALS_RECORDED",
      "WORKUP_IN_PROGRESS",
      "READY_FOR_DOCTOR",
      "IN_CONSULTATION",
      "RX_SIGNED",
      "DISPENSED",
    ]);
    if (currentItem && pastNursingStatuses.has(currentItem.status)) {
      if (currentItem.prescription_id) {
        await handleLoadPrescriptionPriceComparison(currentItem.prescription_id);
      }
      const confirmed = window.confirm(
        `Visit (${currentItem.uhid}) is already at ${currentItem.status}. Record/update vitals anyway?`
      );
      if (!confirmed) {
        return setFeedback(
          `Kept existing ${currentItem.status} state for ${currentItem.uhid}. Loaded existing prescription & 6M comparison if available.`
        );
      }
    }
    try {
      const res = await apiFetch<{ token_number: number; status: string }>(
        `/nursing/visits/${selectedVisitId}/vitals-token`,
        {
          method: "POST",
          body: JSON.stringify({
            bp_systolic: Number(bpSys) || null,
            bp_diastolic: Number(bpDia) || null,
            pulse_bpm: Number(pulse) || null,
            spo2_percent: Number(spo2) || null,
            height_cm: parsedHeight > 0 ? parsedHeight : null,
            weight_kg: parsedWeight > 0 ? parsedWeight : null,
            bmi: computedBmi ? Number(computedBmi) : null,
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
    const currentItem = queue.find((q) => q.visit_id === selectedVisitId);
    const pastWorkupStatuses = new Set([
      "READY_FOR_DOCTOR",
      "IN_CONSULTATION",
      "RX_SIGNED",
      "DISPENSED",
    ]);
    if (currentItem && currentItem.status === "RECEIPT_GENERATED") {
      return setErrorMsg(
        `Visit (${currentItem.uhid}) is still at RECEIPT_GENERATED — record vitals & issue a token in Nursing first before work-up.`
      );
    }
    if (currentItem && pastWorkupStatuses.has(currentItem.status)) {
      if (currentItem.prescription_id) {
        await handleLoadPrescriptionPriceComparison(currentItem.prescription_id);
      }
      const confirmed = window.confirm(
        `Visit (${currentItem.uhid}) is already at ${currentItem.status}. Save/update work-up intake anyway?`
      );
      if (!confirmed) {
        return setFeedback(
          `Kept existing ${currentItem.status} state for ${currentItem.uhid} (work-up already completed or past triage).`
        );
      }
    }
    try {
      const res = await apiFetch<{ status: string }>(
        `/workup/visits/${selectedVisitId}/intake`,
        {
          method: "POST",
          body: JSON.stringify({
            chief_complaint: complaint,
            known_allergies: allergies,
            mark_ready_for_doctor: true,
          }),
        }
      );
      setFeedback(`Work-up completed (${res.status})`);
      await loadQueue();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to save work-up");
    }
  }

  async function loadPatientTreatmentHistory(visitId: string) {
    try {
      const item = queue.find((q) => q.visit_id === visitId) as
        | { patient_id?: string; uhid?: string; mobile_number?: string }
        | undefined;
      if (item?.patient_id) {
        const hist = await apiFetch<DoctorHistoryPayload>(
          `/v3/patients/${encodeURIComponent(item.patient_id)}/history`
        );
        setDoctorHistory(hist);
        return;
      }
      const params = new URLSearchParams();
      if (item?.uhid) params.set("uhid", item.uhid);
      else if (item?.mobile_number) params.set("mobile_number", item.mobile_number);
      if (Array.from(params.keys()).length > 0) {
        const lookup = await apiFetch<{ patient?: { patient_id?: string } }>(
          `/v3/patients/lookup?${params.toString()}`
        );
        if (lookup.patient?.patient_id) {
          const hist = await apiFetch<DoctorHistoryPayload>(
            `/v3/patients/${encodeURIComponent(lookup.patient.patient_id)}/history`
          );
          setDoctorHistory(hist);
        }
      }
    } catch {
      // Keep existing history if lookup is unavailable
    }
  }

  useEffect(() => {
    if (!selectedVisitId) return;
    if (activeTab === "MAIN_DOC" || activeTab === "WORKUP_DOC") {
      void loadPatientTreatmentHistory(selectedVisitId);
    }
  }, [selectedVisitId, activeTab]);

  async function handleStartConsult() {
    clearAlerts();
    if (!selectedVisitId) return setErrorMsg("Select a visit from the queue first.");
    const currentItem = queue.find((q) => q.visit_id === selectedVisitId);
    const pastConsultStatuses = new Set([
      "IN_CONSULTATION",
      "RX_SIGNED",
      "DISPENSED",
    ]);
    if (currentItem && pastConsultStatuses.has(currentItem.status)) {
      if (currentItem.prescription_id) {
        await handleLoadPrescriptionPriceComparison(currentItem.prescription_id);
      }
      const confirmed = window.confirm(
        `Visit (${currentItem.uhid}) is already at ${currentItem.status}. Start/re-open consultation anyway?`
      );
      if (!confirmed) {
        return setFeedback(
          `Kept existing ${currentItem.status} state for ${currentItem.uhid}.`
        );
      }
    }
    try {
      const res = await apiFetch<{ status: string }>(
        `/doctor/visits/${selectedVisitId}/start-consultation`,
        { method: "POST" }
      );
      setFeedback(`Consultation started (${res.status})`);
      await loadQueue();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to start consultation");
    }
  }

  async function handleSignRx(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    if (!selectedVisitId) return setErrorMsg("Select a visit from the queue first.");
    const currentItem = queue.find((q) => q.visit_id === selectedVisitId);
    if (currentItem?.prescription_id) {
      await handleLoadPrescriptionPriceComparison(currentItem.prescription_id);
      const confirmed = window.confirm(
        `Visit (${currentItem.uhid}) already has prescription ${currentItem.prescription_id} (status: ${currentItem.status}). Sign another prescription anyway?`
      );
      if (!confirmed) {
        return setFeedback(
          `Kept existing signed prescription (${currentItem.prescription_id}) for ${currentItem.uhid}. Loaded its 6M validity & price comparison.`
        );
      }
    }
    try {
      if (currentItem?.status === "READY_FOR_DOCTOR") {
        await apiFetch<{ visit_id: string; status: string }>(
          `/doctor/visits/${selectedVisitId}/start-consultation`,
          { method: "POST" }
        );
      }
      const res = await apiFetch<{ prescription_id: string; status: string }>(
        `/doctor/visits/${selectedVisitId}/sign-rx`,
        {
          method: "POST",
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
              },
            ],
          }),
        }
      );
      setCreatedRxId(res.prescription_id);
      if ((res as any).price_comparison) {
        setPriceComparison((res as any).price_comparison);
      }
      setFeedback(`Prescription signed (${res.status}) — ID: ${res.prescription_id}`);
      await loadQueue();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to sign prescription");
    }
  }


  async function handleLoadPrescriptionPriceComparison(rxId: string) {
    if (!rxId) return;
    try {
      const data = await apiFetch<Record<string, unknown>>(
        `/prescriptions/${rxId}/price-comparison`
      );
      setCreatedRxId(rxId);
      setPriceComparison(data);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load prescription price comparison");
    }
  }

  async function handleFetchBilingualFhir() {
    clearAlerts();
    if (!createdRxId) return setErrorMsg("Sign a prescription first to generate Rx ID.");
    try {
      const res = await apiFetch<Record<string, unknown>>(
        `/prescriptions/${createdRxId}/bilingual-fhir`
      );
      setBilingualPreview(JSON.stringify(res, null, 2));
      setFeedback("Loaded Bilingual Rx + HL7 FHIR R4 Bundle");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to fetch FHIR bundle");
    }
  }

  function handlePrintVisitSummary() {
    if (!selectedVisitId) {
      return setErrorMsg("Select a visit from the queue first.");
    }
    const visit = queue.find((q) => q.visit_id === selectedVisitId);
    if (!visit) {
      return setErrorMsg("Visit not found in queue.");
    }

    const patientName = visit.patient_name;
    const uhid = visit.uhid;
    const receiptNumber = visit.receipt_number;
    const tokenNumber = visit.token_number;
    const status = visit.status;
    const chiefComplaint = visit.chief_complaint || "—";
    const vitals = visit.vitals;

    // Build prescription info if available
    let prescriptionHtml = "";
    if (createdRxId && priceComparison) {
      const items = (priceComparison.quotes || []).filter((q: any) => q.is_best_for_item);
      if (items.length > 0) {
        prescriptionHtml = `
          <h3 style="margin: 16px 0 8px; font-size: 14px; color: #1e293b;">Prescription (Price Comparison)</h3>
          <table style="width: 100%; border-collapse: collapse; font-size: 11px;">
            <thead>
              <tr style="background: #f1f5f9;">
                <th style="padding: 4px 8px; border: 1px solid #e2e8f0; text-align: left;">Medicine</th>
                <th style="padding: 4px 8px; border: 1px solid #e2e8f0; text-align: left;">Strength</th>
                <th style="padding: 4px 8px; border: 1px solid #e2e8f0; text-align: left;">Best Platform</th>
                <th style="padding: 4px 8px; border: 1px solid #e2e8f0; text-align: right;">Total (₹)</th>
              </tr>
            </thead>
            <tbody>
              ${items.map((q: any) => `
                <tr>
                  <td style="padding: 4px 8px; border: 1px solid #e2e8f0;">${q.canonical_salt_key || q.brand_name}</td>
                  <td style="padding: 4px 8px; border: 1px solid #e2e8f0;">${q.dosage_strength}</td>
                  <td style="padding: 4px 8px; border: 1px solid #e2e8f0;">${q.platform_name}</td>
                  <td style="padding: 4px 8px; border: 1px solid #e2e8f0; text-align: right;">${q.total_line_inr.toFixed(2)}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
          <p style="margin-top: 8px; font-size: 11px; color: #64748b;">Best Basket Total: <strong>₹${priceComparison.best_total_inr?.toFixed(2)}</strong> | Savings: <strong>₹${priceComparison.estimated_savings_inr?.toFixed(2)}</strong> | Valid: ${priceComparison.is_within_6m ? "Yes (<6M)" : "No (>6M)"}</p>
        `;
      }
    } else if (doctorHistory?.current_visit?.prescription) {
      prescriptionHtml = `
        <h3 style="margin: 16px 0 8px; font-size: 14px; color: #1e293b;">Prescription</h3>
        <p style="font-size: 11px; color: #475569;">Diagnosis: ${doctorHistory.current_visit.prescription.diagnosis_text}</p>
        <p style="font-size: 11px; color: #475569;">Signed: ${doctorHistory.current_visit.prescription.signed_at}</p>
      `;
    }

    const printHtml = `
      <!DOCTYPE html>
      <html>
      <head>
        <title>Visit Summary - ${receiptNumber}</title>
        <style>
          body { font-family: system-ui, -apple-system, sans-serif; margin: 24px; color: #1e293b; line-height: 1.5; }
          .header { border-bottom: 2px solid #334155; padding-bottom: 16px; margin-bottom: 24px; }
          .clinic { font-size: 18px; font-weight: 700; color: #0f172a; margin: 0; }
          .subtitle { font-size: 12px; color: #64748b; margin: 4px 0 0; }
          .section { margin-bottom: 20px; }
          .section-title { font-size: 13px; font-weight: 600; color: #334155; text-transform: uppercase; letter-spacing: 0.5px; margin-bottom: 8px; border-bottom: 1px solid #e2e8f0; padding-bottom: 4px; }
          .row { display: flex; gap: 24px; margin-bottom: 8px; flex-wrap: wrap; }
          .field { flex: 1; min-width: 180px; }
          .label { font-size: 10px; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.5px; }
          .value { font-size: 13px; font-weight: 500; }
          .vitals-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 12px; }
          .vital-item { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 8px 12px; }
          .vital-label { font-size: 10px; color: #94a3b8; text-transform: uppercase; }
          .vital-value { font-size: 14px; font-weight: 600; color: #0f172a; }
          @media print { body { margin: 0; } .no-print { display: none !important; } }
          .print-btn { position: fixed; top: 16px; right: 16px; padding: 8px 16px; background: #334155; color: white; border: none; border-radius: 4px; cursor: pointer; font-size: 12px; }
        </style>
      </head>
      <body>
        <button class="print-btn no-print" onclick="window.print()">Print / Save PDF</button>
        <div class="header">
          <h1 class="clinic">ArogyaSync OPD — Visit Summary</h1>
          <p class="subtitle">Receipt: ${receiptNumber} | Token: ${tokenNumber ?? "N/A"} | Status: ${status} | Date: ${new Date().toLocaleDateString()}</p>
        </div>
        <div class="section">
          <div class="section-title">Patient Details</div>
          <div class="row">
            <div class="field"><div class="label">Name</div><div class="value">${patientName}</div></div>
            <div class="field"><div class="label">UHID</div><div class="value">${uhid}</div></div>
            <div class="field"><div class="label">Visit ID</div><div class="value">${selectedVisitId}</div></div>
          </div>
        </div>
        <div class="section">
          <div class="section-title">Clinical Notes</div>
          <div class="field" style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 12px; font-size: 12px;">
            <div class="label">Chief Complaint</div>
            <div class="value" style="margin-top: 4px; font-weight: 400;">${chiefComplaint}</div>
          </div>
        </div>
        <div class="section">
          <div class="section-title">Vitals</div>
          <div class="vitals-grid">
            <div class="vital-item"><div class="vital-label">BP Systolic</div><div class="vital-value">${vitals.bp_systolic ?? "—"} mmHg</div></div>
            <div class="vital-item"><div class="vital-label">BP Diastolic</div><div class="vital-value">${vitals.bp_diastolic ?? "—"} mmHg</div></div>
            <div class="vital-item"><div class="vital-label">Pulse</div><div class="vital-value">${vitals.pulse_bpm ?? "—"} bpm</div></div>
            <div class="vital-item"><div class="vital-label">SpO₂</div><div class="vital-value">${vitals.spo2_percent ?? "—"}%</div></div>
            <div class="vital-item"><div class="vital-label">Temperature</div><div class="vital-value">${vitals.temp_fahrenheit ?? "—"} °F</div></div>
            <div class="vital-item"><div class="vital-label">Weight</div><div class="vital-value">${vitals.weight_kg ?? "—"} kg</div></div>
          </div>
        </div>
        ${prescriptionHtml}
        <div class="section no-print" style="margin-top: 32px; padding-top: 16px; border-top: 1px dashed #cbd5e1; font-size: 11px; color: #94a3b8; text-align: center;">
          Generated by ArogyaSync OPD — ${new Date().toLocaleString()}
        </div>
      </body>
      </html>
    `;

    const printWindow = window.open("", "_blank", "width=800,height=1000");
    if (printWindow) {
      printWindow.document.write(printHtml);
      printWindow.document.close();
      printWindow.focus();
      // Auto-trigger print after a short delay
      setTimeout(() => printWindow.print(), 300);
      setFeedback("Opened printable visit summary");
    } else {
      setErrorMsg("Popup blocked. Please allow popups for this site.");
    }
  }

  async function handlePharmacyReorderV3(prescriptionId: string) {
    try {
      await apiFetch(`/prescriptions/${encodeURIComponent(prescriptionId)}/reorder`, {
        method: "POST",
        body: JSON.stringify({
          confirmed_days: pharmReorderDays,
          target_clinic_id: clinicId,
        }),
      });
      const qRes = await apiFetch<{ items?: QueueItem[] }>(`/queue/${encodeURIComponent(clinicId.trim() || "CLINIC-01")}`);
      if (qRes.items) setQueue(qRes.items);
    } catch {
      // Keep UI responsive on auth/validation response
    }
  }

  async function handlePharmacyLookup(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    try {
      const res = await apiFetch<{ prescriptions: RxRecord[] }>(
        `/pharmacy/prescriptions/by-mobile/${encodeURIComponent(lookupMobile)}`
      );
      setRxRecords(res.prescriptions);
      setFeedback(res.prescriptions.length > 0 ? `Found ${res.prescriptions.length} prescription(s) in 6-month window` : `No 6-month prescriptions found for ${lookupMobile.trim() || "mobile"}`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Lookup failed");
    }
  }

  async function handleDispenseItem(itemId: string) {
    clearAlerts();
    const confirmed = window.confirm(
      `Confirm dispensing prescription item (${itemId})?`
    );
    if (!confirmed) {
      return setFeedback("Dispense action cancelled.");
    }
    try {
      const res = await apiFetch<{ status: string; dispensed_count: number }>(
        "/pharmacy/dispense",
        {
          method: "POST",
          body: JSON.stringify({ prescription_item_id: itemId }),
        }
      );
      setFeedback(`Dispensed item #${res.dispensed_count} (${res.status})`);
      await handlePharmacyLookup({ preventDefault: () => {} } as React.FormEvent);
      await loadQueue();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Dispense blocked or failed");
    }
  }

  async function handleCompareBasket(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    try {
      const res = await apiFetch<BasketCompareResponse>("/pharmacy/basket-compare", {
        method: "POST",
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
      setFeedback("Basket price comparison completed");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Price comparison failed");
    }
  }

  async function handleSplitOrderBasket(e: React.FormEvent) {
    e.preventDefault();
    clearAlerts();
    setSplitOrderLoading(true);
    try {
      const res = await apiFetch<SplitOrderResponse>("/pharmacy/basket-split-order", {
        method: "POST",
        body: JSON.stringify({
          items: [
            {
              salt_composition: compSalt,
              dosage_strength: compStrength,
              quantity_units: Number(compQty) || 10,
              prescribed_days: splitOrderConfirmedDays || undefined,
              frequency_en: freqEn,
              confirmed_days: splitOrderConfirmedDays || undefined,
            },
          ],
          local_bridge_days: splitOrderBridgeDays,
          confirmed_days: splitOrderConfirmedDays || undefined,
        }),
      });
      setSplitOrderResult(res);
      setFeedback("Split-order optimization completed");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Split-order optimization failed");
    } finally {
      setSplitOrderLoading(false);
    }
  }

  async function handleSplitOrderPrescription(prescriptionId: string) {
    clearAlerts();
    setSplitOrderLoading(true);
    try {
      const res = await apiFetch<SplitOrderResponse>(
        `/prescriptions/${prescriptionId}/split-order?local_bridge_days=${splitOrderBridgeDays}`
      );
      setSplitOrderResult(res);
      setFeedback("Split-order optimization completed for prescription");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Split-order optimization failed");
    } finally {
      setSplitOrderLoading(false);
    }
  }

  useEffect(() => {
    setReceiptNumber((prev) => prev || generateClientReceiptNo());
  }, []);

  if (authChecking) {
    return (
      <main className="min-h-screen bg-slate-50 text-slate-900 flex items-center justify-center p-6">
        <div className="bg-white border border-slate-200 rounded-xl p-6 shadow-sm text-sm text-slate-600">
          Verifying authorized staff session...
        </div>
      </main>
    );
  }

  if (!session) {
    return (
      <main className="min-h-screen bg-slate-50 text-slate-900 flex items-center justify-center p-6">
        <div className="w-full max-w-md bg-white border border-slate-200 rounded-xl p-6 shadow-sm space-y-5">
          <div className="space-y-1">
            <h1 className="text-xl font-bold tracking-tight">ArogyaSync OPD Sign-In</h1>
            <p className="text-xs text-slate-600">
              Authorized staff credentials required. Unauthorized sign-in attempts are rejected.
            </p>
          </div>

          {loginError && (
            <div className="p-3 rounded-lg bg-red-50 border border-red-200 text-red-800 text-xs">
              {loginError}
            </div>
          )}

          <form onSubmit={handleLoginSubmit} className="space-y-4">
            <div className="space-y-1">
              <label className="block text-xs font-medium text-slate-700">Staff Username</label>
              <input
                type="text"
                required
                autoComplete="username"
                className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm"
                placeholder="Enter authorized username"
                value={loginUsername}
                onChange={(e) => setLoginUsername(e.target.value)}
              />
            </div>

            <div className="space-y-1">
              <label className="block text-xs font-medium text-slate-700">Password</label>
              <input
                type="password"
                required
                autoComplete="current-password"
                className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm"
                placeholder="Enter password"
                value={loginPassword}
                onChange={(e) => setLoginPassword(e.target.value)}
              />
            </div>

            <button
              type="submit"
              disabled={signingIn}
              className="w-full py-2.5 px-4 rounded-lg bg-blue-700 hover:bg-blue-800 disabled:opacity-60 text-white text-sm font-medium"
            >
              {signingIn ? "Signing In..." : "Sign In"}
            </button>
          </form>
        </div>
      </main>
    );
  }

  const tabs: { id: WorkspaceTab; label: string }[] = [
    { id: "STAFF_ADMIN", label: "Admin Staff" },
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
              Signed in as <span className="font-mono font-semibold">{session.username}</span> • Role:{" "}
              <span className="font-mono font-semibold">{session.role}</span>
              <span
                className={`ml-3 inline-flex items-center gap-1 text-[10px] font-mono px-1.5 py-0.5 rounded ${
                  wsConnected
                    ? "bg-green-100 text-green-700"
                    : "bg-red-100 text-red-700"
                }`}
              >
                {wsConnected ? "● WS" : "● WS"}
              </span>
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <label className="text-xs font-medium text-slate-600">Clinic ID:</label>
            <input
              className="border border-slate-300 rounded-lg px-3 py-1.5 text-sm w-32"
              value={clinicId}
              onChange={(e) => setClinicId(e.target.value)}
            />
            <Link
              href="/price-comparator"
              className="px-3 py-1.5 rounded-lg border border-slate-300 text-sm font-medium hover:bg-slate-100"
            >
              Price Comparator
            </Link>
            <Link
              href="/patient-portal"
              className="px-3 py-1.5 rounded-lg border border-slate-300 text-sm font-medium hover:bg-slate-100"
            >
              Patient Portal
            </Link>
            <button
              type="button"
              onClick={loadQueue}
              className="px-3 py-1.5 rounded-lg bg-slate-800 text-white text-sm font-medium hover:bg-slate-900"
            >
              Refresh Queue
            </button>
            <button
              type="button"
              onClick={handleSignOut}
              className="px-3 py-1.5 rounded-lg border border-red-300 text-red-700 text-sm font-medium hover:bg-red-50"
            >
              Sign Out
            </button>
          </div>
        </header>

        {feedback && (
          <div
            ref={feedbackRef}
            tabIndex={0}
            role="status"
            aria-live="polite"
            onFocus={() => setBannerFocusTick((t) => t + 1)}
            onBlur={() => setFeedback("")}
            className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-900 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-400"
          >
            {feedback}
          </div>
        )}
        {errorMsg && (
          <div
            ref={errorRef}
            tabIndex={0}
            role="alert"
            aria-live="assertive"
            onFocus={() => setBannerFocusTick((t) => t + 1)}
            onBlur={() => setErrorMsg("")}
            className="p-3 rounded-lg bg-red-50 border border-red-200 text-red-900 text-sm focus:outline-none focus:ring-2 focus:ring-red-400"
          >
            {errorMsg}
          </div>
        )}

        <nav className="flex flex-wrap gap-2">
          {tabs.map((t) => {
            const allowed = isTabAllowedForRole(session.role, t.id);
            return (
              <button
                key={t.id}
                type="button"
                disabled={!allowed}
                onClick={() => setActiveTab(t.id)}
                className={`px-4 py-2 rounded-lg text-sm font-medium transition ${
                  activeTab === t.id
                    ? "bg-blue-700 text-white"
                    : allowed
                    ? "bg-white text-slate-700 border border-slate-200 hover:bg-slate-100"
                    : "bg-slate-100 text-slate-400 border border-slate-200 cursor-not-allowed"
                }`}
              >
                {t.label}
              </button>
            );
          })}
        </nav>

        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <section className="lg:col-span-2 bg-white p-6 rounded-xl border border-slate-200 shadow-sm space-y-4">
            {activeTab === "STAFF_ADMIN" && (
              <div className="space-y-6">
                {session.role !== "ADMIN" ? (
                  <div className="p-4 rounded-lg bg-amber-50 border border-amber-200 text-amber-900 text-sm">
                    Admin privileges are required to manage staff accounts.
                  </div>
                ) : (
                  <>
                    <form onSubmit={handleCreateStaff} className="space-y-4">
                      <h2 className="text-lg font-semibold">Admin Staff Provisioning — Create Account</h2>
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                        <input
                          required
                          className="border p-2 rounded-lg text-sm"
                          placeholder="Staff Username (e.g. nurse_02)"
                          value={staffUsername}
                          onChange={(e) => setStaffUsername(e.target.value)}
                        />
                        <input
                          required
                          className="border p-2 rounded-lg text-sm"
                          placeholder="Staff Full Name"
                          value={staffFullName}
                          onChange={(e) => setStaffFullName(e.target.value)}
                        />
                        <select
                          className="border p-2 rounded-lg text-sm"
                          value={staffRole}
                          onChange={(e) => setStaffRole(e.target.value as StaffRole)}
                        >
                          <option value="RECEPTION">RECEPTION</option>
                          <option value="NURSE">NURSE</option>
                          <option value="WORKUP_DOC">WORKUP_DOC</option>
                          <option value="MAIN_DOC">MAIN_DOC</option>
                          <option value="PHARMACIST">PHARMACIST</option>
                          <option value="ADMIN">ADMIN</option>
                        </select>
                        <input
                          className="border p-2 rounded-lg text-sm"
                          placeholder="Clinic ID (e.g. CLINIC-01)"
                          value={staffClinicId}
                          onChange={(e) => setStaffClinicId(e.target.value)}
                        />
                        <input
                          type="password"
                          required
                          className="border p-2 rounded-lg text-sm sm:col-span-2"
                          placeholder="Initial Staff Password"
                          value={staffPassword}
                          onChange={(e) => setStaffPassword(e.target.value)}
                        />
                      </div>
                      <button
                        type="submit"
                        disabled={submittingStaff}
                        className="px-4 py-2 rounded-lg bg-blue-700 hover:bg-blue-800 disabled:opacity-60 text-white text-sm font-medium"
                      >
                        {submittingStaff ? "Saving..." : "Create Staff Account"}
                      </button>
                    </form>

                    <hr className="border-slate-200" />

                    <form onSubmit={handleDeactivateStaff} className="space-y-3">
                      <h3 className="text-base font-semibold">Deactivate Staff Account</h3>
                      <div className="flex flex-wrap gap-2">
                        <input
                          required
                          className="flex-1 min-w-[200px] border p-2 rounded-lg text-sm"
                          placeholder="Username to deactivate"
                          value={deactivateUsername}
                          onChange={(e) => setDeactivateUsername(e.target.value)}
                        />
                        <button
                          type="submit"
                          disabled={submittingStaff}
                          className="px-4 py-2 rounded-lg bg-red-700 hover:bg-red-800 disabled:opacity-60 text-white text-sm font-medium"
                        >
                          Deactivate Account
                        </button>
                      </div>
                    </form>

                    {managedStaff.length > 0 && (
                      <div className="space-y-2 pt-2">
                        <h3 className="text-sm font-semibold text-slate-700">
                          Recent Session Account Actions
                        </h3>
                        <ul className="space-y-2">
                          {managedStaff.map((acct) => (
                            <li
                              key={acct.username}
                              className="flex items-center justify-between border border-slate-200 rounded-lg px-3 py-2 text-xs bg-slate-50"
                            >
                              <div>
                                <span className="font-mono font-semibold">{acct.username}</span> ({acct.full_name}) •{" "}
                                <span className="font-mono">{acct.role}</span> • {acct.clinic_id}
                              </div>
                              <div className="flex items-center gap-2">
                                <span
                                  className={`px-2 py-0.5 rounded font-mono ${
                                    acct.is_active
                                      ? "bg-emerald-100 text-emerald-800"
                                      : "bg-red-100 text-red-800"
                                  }`}
                                >
                                  {acct.is_active ? "ACTIVE" : "INACTIVE"}
                                </span>
                                <span className="text-slate-400">{acct.updated_at}</span>
                              </div>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </>
                )}
              </div>
            )}

            {activeTab === "RECEPTION" && (
              <form onSubmit={handleReceptionSubmit} className="space-y-4">
                <h2 className="text-lg font-semibold">Reception — Register Visit &amp; Issue Receipt</h2>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <div className="flex items-center gap-2">
                    <input className="w-full border p-2 rounded-lg text-sm" placeholder="UHID" value={uhid} onChange={(e) => setUhid(e.target.value)} />
                    <button
                      type="button"
                      onClick={handleGenerateNewUhid}
                      className="shrink-0 px-3 py-2 rounded-lg border border-slate-300 bg-slate-100 hover:bg-slate-200 text-slate-800 text-xs font-medium"
                    >
                      New UHID
                    </button>
                  </div>
                  <input className="border p-2 rounded-lg text-sm" placeholder="Patient Full Name" value={fullName} onChange={(e) => setFullName(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="Mobile Number" value={mobileNumber} onChange={(e) => setMobileNumber(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="Gender" value={gender} onChange={(e) => setGender(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="Receipt Number" value={receiptNumber} onChange={(e) => setReceiptNumber(e.target.value)} />
                  <input className="border p-2 rounded-lg text-sm" placeholder="Consultation Fee (INR)" value={feeInr} onChange={(e) => setFeeInr(e.target.value)} />
                </div>
                <button type="submit" className="px-4 py-2 rounded-lg bg-blue-700 text-white text-sm font-medium">
                  Create Visit Receipt
                </button>
              </form>
            )}

            {activeTab === "NURSE" && (
              <form onSubmit={handleNursingVitals} className="space-y-4">
                <h2 className="text-lg font-semibold">Nursing Station — Record Vitals &amp; Issue Token</h2>
                <p className="text-xs font-medium text-blue-800 bg-blue-50 border border-blue-200 rounded-md px-3 py-1.5">Handoff: Vitals + Queue Token -&gt; Work-Up File &amp; Receipt Handoff</p>
                {(() => {
                  const activeItem = queue.find((q) => q.visit_id === selectedVisitId);
                  if (!selectedVisitId) {
                    return <p className="text-xs text-slate-500 font-mono">Selected Visit: None</p>;
                  }
                  return (
                    <p className="text-xs text-slate-600 font-mono">
                      Selected UHID: <strong className="text-slate-900">{activeItem?.uhid || selectedVisitId}</strong>
                      {activeItem ? ` (${activeItem.patient_name} • ${activeItem.status})` : ""} • Visit ID: {selectedVisitId}
                    </p>
                  );
                })()}
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">BP Systolic (mmHg)</label>
                    <input className="w-full border p-2 rounded-lg text-sm" placeholder="BP Systolic" value={bpSys} onChange={(e) => setBpSys(e.target.value)} />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">BP Diastolic (mmHg)</label>
                    <input className="w-full border p-2 rounded-lg text-sm" placeholder="BP Diastolic" value={bpDia} onChange={(e) => setBpDia(e.target.value)} />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">Pulse BPM</label>
                    <input className="w-full border p-2 rounded-lg text-sm" placeholder="Pulse BPM" value={pulse} onChange={(e) => setPulse(e.target.value)} />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">SpO2 %</label>
                    <input className="w-full border p-2 rounded-lg text-sm" placeholder="SpO2 %" value={spo2} onChange={(e) => setSpo2(e.target.value)} />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">Height (cm)</label>
                    <input type="number" step="0.1" className="w-full border p-2 rounded-lg text-sm" placeholder="Height in cm" value={heightCm} onChange={(e) => setHeightCm(e.target.value)} />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">Weight (kg)</label>
                    <input type="number" step="0.1" className="w-full border p-2 rounded-lg text-sm" placeholder="Weight in kg" value={weightKg} onChange={(e) => setWeightKg(e.target.value)} />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-700 mb-1">Calculated BMI (kg/m²)</label>
                    <div className="w-full border bg-slate-50 p-2 rounded-lg text-sm font-medium text-slate-800">
                      {computedBmi ? `${computedBmi} kg/m²` : "Enter height & weight"}
                    </div>
                  </div>
                </div>
                <button type="submit" className="px-4 py-2 rounded-lg bg-blue-700 text-white text-sm font-medium">
                  Save Vitals &amp; Assign Token
                </button>
              </form>
            )}

            {activeTab === "WORKUP_DOC" && (
              <form onSubmit={handleWorkupSubmit} className="space-y-4">
                <h2 className="text-lg font-semibold">Work-Up Doctor — Intake &amp; Triage</h2>
                <p className="text-xs font-medium text-amber-900 bg-amber-50 border border-amber-200 rounded-md px-3 py-1.5">Handoff: Triage Complete -&gt; File Returned to Nursing Station for Main Doctor Call</p>
                {(() => {
                  const activeItem = queue.find((q) => q.visit_id === selectedVisitId);
                  if (!selectedVisitId) {
                    return <p className="text-xs text-slate-500 font-mono">Selected Visit: None</p>;
                  }
                  return (
                    <p className="text-xs text-slate-600 font-mono">
                      Selected UHID: <strong className="text-slate-900">{activeItem?.uhid || selectedVisitId}</strong>
                      {activeItem ? ` (${activeItem.patient_name} • ${activeItem.status})` : ""} • Visit ID: {selectedVisitId}
                    </p>
                  );
                })()}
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
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs">
                  <span className="font-medium text-slate-700">
                    Handoff: Called by Nursing Token -&gt; Current &amp; Past Treatment History
                  </span>
                  <button
                    type="button"
                    onClick={() => selectedVisitId && loadPatientTreatmentHistory(selectedVisitId)}
                    className="rounded border border-slate-300 bg-white px-2.5 py-1 font-medium text-slate-800 hover:bg-slate-100"
                  >
                    Load Current &amp; Past History
                  </button>
                </div>
                {doctorHistory && (
                  <div className="rounded-xl border border-slate-200 bg-white p-3.5 space-y-2.5 text-xs">
                    <div className="font-semibold text-slate-900">
                      Patient History — {doctorHistory.patient?.full_name || "Patient"} ({doctorHistory.patient?.uhid || "UHID"})
                    </div>
                    {doctorHistory.current_visit && (
                      <div className="rounded-lg bg-blue-50/70 border border-blue-100 p-2.5">
                        <div className="font-semibold text-blue-950">
                          Current Visit ({doctorHistory.current_visit.visit_date}) • Token #{doctorHistory.current_visit.token_number ?? "N/A"} • {doctorHistory.current_visit.status}
                        </div>
                        <div className="text-slate-700 mt-0.5">
                          Receipt: {doctorHistory.current_visit.receipt_number}
                          {doctorHistory.current_visit.chief_complaint ? ` • Complaint: ${doctorHistory.current_visit.chief_complaint}` : ""}
                          {doctorHistory.current_visit.known_allergies ? ` • Allergies: ${doctorHistory.current_visit.known_allergies}` : ""}
                        </div>
                      </div>
                    )}
                    <div>
                      <div className="font-semibold text-slate-700 mb-1">
                        Past Visits ({doctorHistory.past_visits?.length || 0})
                      </div>
                      {doctorHistory.past_visits && doctorHistory.past_visits.length > 0 ? (
                        <ul className="space-y-1.5">
                          {doctorHistory.past_visits.map((pv) => (
                            <li key={pv.visit_id} className="rounded border border-slate-200 p-2 text-slate-700">
                              <span className="font-medium text-slate-900">{pv.visit_date}</span> ({pv.receipt_number}) • {pv.status}
                              {pv.prescription?.diagnosis_text ? ` • Rx: ${pv.prescription.diagnosis_text}` : ""}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <div className="text-slate-500">No earlier visits recorded yet.</div>
                      )}
                    </div>
                  </div>
                )}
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
                    <button
                      type="button"
                      onClick={handlePrintVisitSummary}
                      className="px-4 py-2 rounded-lg bg-slate-900 text-white text-sm font-medium hover:bg-slate-800"
                    >
                      Print / Save PDF Summary
                    </button>
                  </div>
                </form>
                {bilingualPreview && (
                  <pre className="p-3 rounded-lg bg-slate-900 text-slate-100 text-xs overflow-x-auto max-h-64">
                    {bilingualPreview}
                  </pre>
                )}
                {priceComparison && (
                  <div className="p-4 rounded-lg border border-emerald-200 bg-emerald-50/60 space-y-2 text-sm">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-slate-900">
                        AI Medicine Price Comparison
                      </span>
                      <span className={`px-2 py-0.5 rounded text-xs font-medium ${
                        priceComparison.is_within_6m
                          ? "bg-emerald-700 text-white"
                          : "bg-amber-600 text-white"
                      }`}>
                        {priceComparison.is_within_6m ? "Valid (<6M Reorder OK)" : "Expired (>6M)"}
                      </span>
                    </div>
                    <p className="text-xs text-slate-600">
                      Valid until: <span className="font-mono">{priceComparison.valid_until}</span>
                    </p>
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 pt-1 text-xs">
                      <div className="p-2 rounded bg-white border border-slate-200">
                        <div className="text-slate-500">Best Platform</div>
                        <div className="font-semibold text-slate-900">{priceComparison.best_platform || "N/A"}</div>
                      </div>
                      <div className="p-2 rounded bg-white border border-slate-200">
                        <div className="text-slate-500">Best Basket Total</div>
                        <div className="font-semibold text-emerald-800">₹{priceComparison.best_total_inr ?? "—"}</div>
                      </div>
                      <div className="p-2 rounded bg-white border border-slate-200">
                        <div className="text-slate-500">Est. Savings</div>
                        <div className="font-semibold text-blue-800">₹{priceComparison.estimated_savings_inr ?? 0}</div>
                      </div>
                    </div>
                  </div>
                )}
              </div>
            )}

            {activeTab === "PHARMACIST" && (
              <div className="space-y-4">
                <h2 className="text-lg font-semibold">Pharmacist — 6-Month Rx Lookup, Reorder &amp; Dispense</h2>
                <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-2.5 text-xs">
                  <input
                    className="flex-1 min-w-[180px] border bg-white p-1.5 rounded text-xs"
                    placeholder="Primary Key: ABHA ID / Address (optional)"
                    value={pharmAbhaKey}
                    onChange={(e) => setPharmAbhaKey(e.target.value)}
                  />
                  <label className="flex items-center gap-1.5 text-slate-700 font-medium">
                    Reorder Days:
                    <input
                      type="number"
                      min={1}
                      max={180}
                      value={pharmReorderDays}
                      onChange={(e) => setPharmReorderDays(Math.max(1, Number(e.target.value) || 1))}
                      className="w-16 border bg-white p-1 rounded text-xs"
                    />
                  </label>

                </div>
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
                          <div className="flex items-center gap-2">
                            <button
                              type="button"
                              onClick={() => handleLoadPrescriptionPriceComparison(rx.prescription_id)}
                              className="px-3 py-1 rounded bg-indigo-700 text-white text-xs font-medium hover:bg-indigo-800"
                            >
                              Price & 6M Check
                            </button>
                            <button type="button" onClick={() => handlePharmacyReorderV3(rx.prescription_id)} className="px-3 py-1.5 rounded-lg border border-emerald-600 text-emerald-700 text-xs font-medium hover:bg-emerald-50 mr-2">Reorder (6M)</button>
                        <button
                              type="button"
                              onClick={() => handleDispenseItem(it.id)}
                              className="px-3 py-1 rounded bg-emerald-700 text-white text-xs font-medium hover:bg-emerald-800"
                            >
                              Dispense
                            </button>
                            <button
                              type="button"
                              onClick={() => handleSplitOrderPrescription(rx.prescription_id)}
                              disabled={splitOrderLoading}
                              className="px-3 py-1 rounded bg-violet-700 text-white text-xs font-medium hover:bg-violet-800 disabled:opacity-50"
                            >
                              {splitOrderLoading ? "Optimizing..." : "Split-Order"}
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
                {splitOrderResult && (
                  <div className="p-4 rounded-lg border border-violet-200 bg-violet-50/60 space-y-2 text-sm">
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
                    <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 pt-1 text-xs">
                      <div className="p-2 rounded bg-white border border-slate-200">
                        <div className="text-slate-500">Local Only Total</div>
                        <div className="font-semibold text-slate-900">₹{splitOrderResult.total_local_only_inr}</div>
                      </div>
                      <div className="p-2 rounded bg-white border border-slate-200">
                        <div className="text-slate-500">Online Only Total</div>
                        <div className="font-semibold text-blue-800">₹{splitOrderResult.total_online_only_inr}</div>
                      </div>
                      <div className="p-2 rounded bg-white border border-slate-200">
                        <div className="text-slate-500">Split-Order Total</div>
                        <div className="font-semibold text-violet-800">₹{splitOrderResult.total_split_order_inr}</div>
                      </div>
                      <div className="p-2 rounded bg-white border border-slate-200">
                        <div className="text-slate-500">Savings vs Best</div>
                        <div className="font-semibold text-emerald-800">
                          ₹{Math.max(splitOrderResult.total_savings_vs_local_only_inr, splitOrderResult.total_savings_vs_online_only_inr)}
                        </div>
                      </div>
                    </div>
                    <div className="space-y-2">
                      {splitOrderResult.items.map((item, idx) => (
                        <div key={idx} className="border border-slate-200 rounded-lg p-3 space-y-2 bg-white">
                          <div className="font-medium text-sm">
                            {item.salt_composition} ({item.dosage_strength}) — Total Units: {item.total_required_units}
                          </div>
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                            <div className="p-2 rounded bg-emerald-50 border border-emerald-200">
                              <div className="font-semibold text-emerald-900">Local Bridge ({item.best_local_platform})</div>
                              <div>Packs: {item.local_packs} × {item.local_bridge_units / item.local_packs} units = {item.local_bridge_units} units</div>
                              <div className="font-mono mt-1">₹{item.local_total_inr}</div>
                            </div>
                            <div className="p-2 rounded bg-blue-50 border border-blue-200">
                              <div className="font-semibold text-blue-900">Online ({item.best_online_platform})</div>
                              <div>Packs: {item.online_packs} × {item.online_units / item.online_packs} units = {item.online_units} units</div>
                              <div className="font-mono mt-1">₹{item.online_total_inr}</div>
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
                  </div>
                )}
                {priceComparison && (
                  <div className="p-4 rounded-lg border border-emerald-200 bg-emerald-50/60 space-y-2 text-sm">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-slate-900">
                        AI Medicine Price Comparison
                      </span>
                      <span className={`px-2 py-0.5 rounded text-xs font-medium ${
                        priceComparison.is_within_6m
                          ? "bg-emerald-700 text-white"
                          : "bg-amber-600 text-white"
                      }`}>
                        {priceComparison.is_within_6m ? "Valid (<6M Reorder OK)" : "Expired (>6M)"}
                      </span>
                    </div>
                    <p className="text-xs text-slate-600">
                      Valid until: <span className="font-mono">{priceComparison.valid_until}</span>
                    </p>
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 pt-1 text-xs">
                      <div className="p-2 rounded bg-white border border-slate-200">
                        <div className="text-slate-500">Best Platform</div>
                        <div className="font-semibold text-slate-900">{priceComparison.best_platform || "N/A"}</div>
                      </div>
                      <div className="p-2 rounded bg-white border border-slate-200">
                        <div className="text-slate-500">Best Basket Total</div>
                        <div className="font-semibold text-emerald-800">₹{priceComparison.best_total_inr ?? "—"}</div>
                      </div>
                      <div className="p-2 rounded bg-white border border-slate-200">
                        <div className="text-slate-500">Est. Savings</div>
                        <div className="font-semibold text-blue-800">₹{priceComparison.estimated_savings_inr ?? 0}</div>
                      </div>
                    </div>
                  </div>
                )}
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
                <hr className="border-slate-200" />
                <div className="space-y-3">
                  <h3 className="text-md font-semibold text-violet-800">Smart Split-Order Optimizer</h3>
                  <div className="grid grid-cols-1 sm:grid-cols-5 gap-2">
                    <input
                      className="border p-2 rounded-lg text-sm"
                      placeholder="Salt (e.g., Paracetamol)"
                      value={compSalt}
                      onChange={(e) => setCompSalt(e.target.value)}
                    />
                    <input
                      className="border p-2 rounded-lg text-sm"
                      placeholder="Strength (e.g., 650 mg)"
                      value={compStrength}
                      onChange={(e) => setCompStrength(e.target.value)}
                    />
                    <input
                      type="number"
                      min={1}
                      className="border p-2 rounded-lg text-sm"
                      placeholder="Units"
                      value={compQty}
                      onChange={(e) => setCompQty(e.target.value)}
                    />
                    <input
                      type="number"
                      min={0}
                      max={14}
                      className="border p-2 rounded-lg text-sm"
                      placeholder="Bridge Days (0-14)"
                      value={splitOrderBridgeDays}
                      onChange={(e) => setSplitOrderBridgeDays(Math.min(14, Math.max(0, Number(e.target.value) || 0)))}
                    />
                    <input
                      type="number"
                      min={1}
                      max={180}
                      className="border p-2 rounded-lg text-sm"
                      placeholder="Confirmed Days (optional)"
                      value={splitOrderConfirmedDays || ""}
                      onChange={(e) => setSplitOrderConfirmedDays(e.target.value ? Number(e.target.value) : null)}
                    />
                  </div>
                  <div className="flex flex-wrap gap-3">
                    <button
                      type="button"
                      onClick={handleSplitOrderBasket}
                      disabled={splitOrderLoading}
                      className="px-4 py-2 rounded-lg bg-violet-700 text-white text-sm font-medium hover:bg-violet-800 disabled:opacity-50"
                    >
                      {splitOrderLoading ? "Optimizing..." : "Optimize Split-Order"}
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setSplitOrderResult(null);
                        setFeedback("Split-order results cleared");
                      }}
                      className="px-4 py-2 rounded-lg border border-slate-300 text-sm font-medium hover:bg-slate-100"
                    >
                      Clear Results
                    </button>
                  </div>
                  {splitOrderResult && (
                    <div className="p-4 rounded-lg border border-violet-200 bg-violet-50/60 space-y-2 text-sm">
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
                      <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 pt-1 text-xs">
                        <div className="p-2 rounded bg-white border border-slate-200">
                          <div className="text-slate-500">Local Only Total</div>
                          <div className="font-semibold text-slate-900">₹{splitOrderResult.total_local_only_inr}</div>
                        </div>
                        <div className="p-2 rounded bg-white border border-slate-200">
                          <div className="text-slate-500">Online Only Total</div>
                          <div className="font-semibold text-blue-800">₹{splitOrderResult.total_online_only_inr}</div>
                        </div>
                        <div className="p-2 rounded bg-white border border-slate-200">
                          <div className="text-slate-500">Split-Order Total</div>
                          <div className="font-semibold text-violet-800">₹{splitOrderResult.total_split_order_inr}</div>
                        </div>
                        <div className="p-2 rounded bg-white border border-slate-200">
                          <div className="text-slate-500">Savings vs Best</div>
                          <div className="font-semibold text-emerald-800">
                            ₹{Math.max(splitOrderResult.total_savings_vs_local_only_inr, splitOrderResult.total_savings_vs_online_only_inr)}
                          </div>
                        </div>
                      </div>
                      <div className="space-y-2">
                        {splitOrderResult.items.map((item, idx) => (
                          <div key={idx} className="border border-slate-200 rounded-lg p-3 space-y-2 bg-white">
                            <div className="font-medium text-sm">
                              {item.salt_composition} ({item.dosage_strength}) — Total Units: {item.total_required_units}
                            </div>
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                              <div className="p-2 rounded bg-emerald-50 border border-emerald-200">
                                <div className="font-semibold text-emerald-900">Local Bridge ({item.best_local_platform})</div>
                                <div>Packs: {item.local_packs} × {item.local_bridge_units / item.local_packs} units = {item.local_bridge_units} units</div>
                                <div className="font-mono mt-1">₹{item.local_total_inr}</div>
                              </div>
                              <div className="p-2 rounded bg-blue-50 border border-blue-200">
                                <div className="font-semibold text-blue-900">Online ({item.best_online_platform})</div>
                                <div>Packs: {item.online_packs} × {item.online_units / item.online_packs} units = {item.online_units} units</div>
                                <div className="font-mono mt-1">₹{item.online_total_inr}</div>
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
                    </div>
                  )}
                </div>
              </div>
            )}
          </section>

          <aside className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm space-y-3">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-lg font-semibold">Today&apos;s Queue ({clinicId})</h2>
              <div className="flex items-center gap-2">
                <span
                  className={`inline-flex items-center gap-1 text-[10px] font-mono px-1.5 py-0.5 rounded ${
                    wsConnected
                      ? "bg-green-100 text-green-700"
                      : "bg-red-100 text-red-700"
                  }`}
                >
                  {wsConnected ? "● WS" : "● WS"}
                </span>
                <span className="text-xs font-mono text-slate-500">{queue.length} total</span>
              </div>
            </div>
            {queue.length > 0 && (
              <div className="space-y-2">
                <input
                  type="text"
                  value={queueFilter}
                  onChange={(e) => setQueueFilter(e.target.value)}
                  placeholder="Filter by UHID, name, or status..."
                  className="w-full border border-slate-300 px-3 py-1.5 rounded-lg text-xs"
                />
                <label className="flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={latestPerUhid}
                    onChange={(e) => setLatestPerUhid(e.target.checked)}
                    className="rounded border-slate-300"
                  />
                  <span>Show latest visit per UHID (uncheck for all visits)</span>
                </label>
              </div>
            )}
            {queue.length === 0 ? (
              <p className="text-sm text-slate-500">No visits recorded yet for today.</p>
            ) : (() => {
              const q = queueFilter.trim().toLowerCase();
              const countsByUhid = new Map<string, number>();
              for (const row of queue) {
                countsByUhid.set(row.uhid, (countsByUhid.get(row.uhid) ?? 0) + 1);
              }
              let displayQueue = queue;
              if (latestPerUhid) {
                const seen = new Set<string>();
                const deduped: QueueItem[] = [];
                for (let i = queue.length - 1; i >= 0; i -= 1) {
                  const row = queue[i];
                  if (!seen.has(row.uhid)) {
                    seen.add(row.uhid);
                    deduped.push(row);
                  }
                }
                displayQueue = deduped.reverse();
              }
              if (q) {
                displayQueue = displayQueue.filter(
                  (row) =>
                    row.uhid.toLowerCase().includes(q) ||
                    row.patient_name.toLowerCase().includes(q) ||
                    row.status.toLowerCase().includes(q) ||
                    (row.receipt_number ?? "").toLowerCase().includes(q)
                );
              }
              if (displayQueue.length === 0) {
                return <p className="text-sm text-slate-500">No matching visits in queue.</p>;
              }
              return (
                <ul className="space-y-2">
                  {displayQueue.map((item) => {
                    const selected = item.visit_id === selectedVisitId;
                    const visitCount = countsByUhid.get(item.uhid) ?? 1;
                    return (
                      <li key={item.visit_id}>
                        <button
                          type="button"
                          onClick={() => {
                            setSelectedVisitId(item.visit_id);
                            if (item.prescription_id) {
                              void handleLoadPrescriptionPriceComparison(item.prescription_id);
                            }
                            if (item.mobile_number) {
                              setLookupMobile(item.mobile_number);
                            }
                          }}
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
                          <div className="text-xs text-slate-600 mt-1 flex items-center justify-between gap-2">
                            <span>
                              {item.uhid} • <span className="font-mono">{item.status}</span>
                            </span>
                            {visitCount > 1 && (
                              <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 font-mono text-[11px]">
                                {visitCount} visits
                              </span>
                            )}
                          </div>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              );
            })()}
          </aside>
        </div>
      </div>
    </main>
  );
}
