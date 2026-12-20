"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Ban,
  Building2,
  CheckCircle2,
  Copy,
  Database,
  Download,
  ExternalLink,
  FileSpreadsheet,
  FileText,
  History,
  Inbox,
  Loader2,
  Mail,
  Rocket,
  Search,
  Send,
  ShieldCheck,
  Sparkles,
  Square,
  Target,
  Upload,
  UserCheck,
  X,
} from "lucide-react";

const API_BASE = "http://localhost:8000";

type TabId = "deploy" | "intel" | "approval" | "inbox";
type SequenceChannel =
  | "email_1"
  | "email_2"
  | "email_3"
  | "linkedin_note"
  | "linkedin_dm";

interface ClientDNA {
  product_summary: string;
  core_value_prop: string;
  target_buyer_titles: string[];
  proof_points: string[];
}

interface Prospect {
  id: number;
  mission_id: number;
  company_name: string;
  domain: string;
  icp_fit_score: number;
  profile_fit: number;
  stack_or_need_fit: number;
  buying_signal: number;
  reachability: number;
  is_competitor: boolean;
  disqualified_reason: string;
  why_this_lead: string;
  fit_reasoning: string;
  verified_buying_trigger: string;
  trigger_source_url: string;
  unverified_trigger: boolean;
  likely_pain_point: string;
  recommended_angle: string;
  target_persona_title: string;
  email_1_subject: string;
  email_1_body: string;
  email_2_followup: string;
  email_3_breakup: string;
  linkedin_connection_note: string;
  linkedin_dm_followup: string;
  compliance_passed: boolean;
  compliance_notes: string;
  contact_name: string;
  verified_email: string;
  email_verification_status: string;
  approved: boolean;
  status: string;
  sent_to_email?: string | null;
  sent_at?: string | null;
}

interface MissionJobStatus {
  mission_id: number;
  status: string;
  stage: string;
  processed: number;
  total: number;
  rejected_count: number;
  estimated_cost_usd: number;
  error_message?: string | null;
}

interface QuotaSummary {
  providers: {
    tavily?: { used: number; cap: number; remaining: number };
    serper?: { used: number; cap: number; remaining: number };
    serpapi?: { used: number; cap: number; remaining: number };
    apollo_match?: { used: number; cap: number; remaining: number };
  };
  mesh_today_usd: number;
}

interface MissionDetail {
  id: number;
  client_url: string;
  client_name: string;
  icp_description?: string;
  client_dna: ClientDNA;
  status: string;
  created_at: string;
  prospects: Prospect[];
  job?: MissionJobStatus | null;
}

interface PresetTarget {
  company_name: string;
  job_title: string;
  location: string;
  industries: string;
  salary_range: string;
  posted_time: string;
  job_url: string;
}

interface TriageResult {
  id?: number;
  category: "INTERESTED" | "SOFT_OBJECTION" | "REFERRAL" | "OOO" | "UNSUBSCRIBE";
  confidence: number;
  recommended_action: string;
  crm_stage_update: string;
  drafted_reply: string;
}

interface SyncedInboxMessage {
  from_name: string;
  from_email: string;
  subject: string;
  body: string;
  message_id: string;
  triage: TriageResult | null;
  triage_error?: string | null;
}

interface MissionSummary {
  id: number;
  client_url: string;
  client_name: string;
  status: string;
  created_at: string;
  prospect_count: number;
  approved_count: number;
}

interface LedgerItem {
  id: number;
  mission_id: number;
  company_name: string;
  domain: string;
  contact_name: string;
  verified_email: string;
  sent_to_email: string | null;
  status: string;
  sent_at: string | null;
  created_at: string;
}

const DEMO_REPLIES: Record<
  "Interested" | "Soft Objection" | "Referral" | "Out of Office",
  { prospect_name: string; company_name: string; reply_text: string }
> = {
  Interested: {
    prospect_name: "Alex Rivera",
    company_name: "Vic.ai",
    reply_text:
      "Hey, thanks for reaching out. We are scaling our SDR team this quarter and evaluating AI outbound tooling. Happy to take a quick 15-minute look next Tuesday afternoon.",
  },
  "Soft Objection": {
    prospect_name: "Jordan Lee",
    company_name: "Beyonk",
    reply_text:
      "Appreciate the note, but we already use a legacy sales engagement platform and don't have budget until Q3. Maybe circle back later?",
  },
  Referral: {
    prospect_name: "Taylor Brooks",
    company_name: "Droplet",
    reply_text:
      "I'm not the right person for outbound tooling—you should reach out to our VP of Revenue Operations, Priya Nair (priya@droplet.io), she owns SDR stack decisions.",
  },
  "Out of Office": {
    prospect_name: "Morgan Patel",
    company_name: "Quantum Machines",
    reply_text:
      "Thanks for your email. I am currently out of the office at a conference with limited email access and will return on Monday, Dec 8.",
  },
};

export default function CommandCenterPage() {
  const [activeTab, setActiveTab] = useState<TabId>("deploy");
  const [backendOnline, setBackendOnline] = useState<boolean | null>(null);
  const [quotas, setQuotas] = useState<QuotaSummary | null>(null);
  const [missionsList, setMissionsList] = useState<MissionSummary[]>([]);
  const [ledgerOpen, setLedgerOpen] = useState(false);
  const [ledgerItems, setLedgerItems] = useState<LedgerItem[]>([]);
  const [loadingLedger, setLoadingLedger] = useState(false);
  const [useJevPrefilter, setUseJevPrefilter] = useState(false);

  // Tab 1: Deploy Mission state
  const [clientUrl, setClientUrl] = useState("https://seshankailabs.com/");
  const [icpDescription, setIcpDescription] = useState(
    "B2B companies & founders needing B2B Lead Intelligence, Founder Executive Websites, and Custom AI Employees"
  );
  const [bookingLink, setBookingLink] = useState("https://cal.com/seshank-ai-labs/15min");
  const [targetCompaniesText, setTargetCompaniesText] = useState(
    "Vic.ai\nBeyonk\nDroplet"
  );
  const [excludedCompaniesText, setExcludedCompaniesText] = useState("");
  const [maxDeepResearch, setMaxDeepResearch] = useState(20);
  const [stagedLeads, setStagedLeads] = useState<Record<string, unknown>[] | null>(null);
  const [csvMeta, setCsvMeta] = useState<{ schema: string; count: number; filename: string } | null>(null);
  const [uploadingCsv, setUploadingCsv] = useState(false);
  const [isDraggingCsv, setIsDraggingCsv] = useState(false);
  const [loadingPresets, setLoadingPresets] = useState(false);
  const [extractingIcp, setExtractingIcp] = useState(false);
  const [launching, setLaunching] = useState(false);
  const [stoppingMission, setStoppingMission] = useState(false);
  const [activeMissionId, setActiveMissionId] = useState<number | null>(null);
  const [jobProgress, setJobProgress] = useState<MissionJobStatus | null>(null);
  const [deployError, setDeployError] = useState<string | null>(null);
  const stopRequestedRef = useRef(false);

  // Active Mission & Prospects
  const [mission, setMission] = useState<MissionDetail | null>(null);
  const [selectedProspectId, setSelectedProspectId] = useState<number | null>(null);
  const [activeChannel, setActiveChannel] = useState<SequenceChannel>("email_1");
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [approvingId, setApprovingId] = useState<number | null>(null);
  const [recipientEmail, setRecipientEmail] = useState("seshank@seshankailabs.com");
  const [sendingProspectId, setSendingProspectId] = useState<number | null>(null);
  const [enrichingProspectId, setEnrichingProspectId] = useState<number | null>(null);
  const [sendEmailError, setSendEmailError] = useState<string | null>(null);

  // Tab 4: AI Inbox Copilot state
  const [triageProspectName, setTriageProspectName] = useState("Alex Rivera");
  const [triageCompanyName, setTriageCompanyName] = useState("Vic.ai");
  const [replyText, setReplyText] = useState(DEMO_REPLIES.Interested.reply_text);
  const [triaging, setTriaging] = useState(false);
  const [triageResult, setTriageResult] = useState<TriageResult | null>(null);
  const [triageError, setTriageError] = useState<string | null>(null);
  const [syncingInbox, setSyncingInbox] = useState(false);
  const [syncedMessages, setSyncedMessages] = useState<SyncedInboxMessage[]>([]);
  const [replyToEmail, setReplyToEmail] = useState("seshank@seshankailabs.com");
  const [replySubject, setReplySubject] = useState("Re: Quick question");
  const [replyToMessageId, setReplyToMessageId] = useState<string | null>(null);
  const [sendingReply, setSendingReply] = useState(false);
  const [replySentOk, setReplySentOk] = useState(false);

  const refreshQuotas = async () => {
    try {
      const res = await fetch(`${API_BASE}/api/quotas`);
      if (res.ok) setQuotas(await res.json());
    } catch {
      // ignore transient error
    }
  };

  const refreshMissionsList = async () => {
    try {
      const res = await fetch(`${API_BASE}/api/missions`);
      if (res.ok) {
        const data = await res.json();
        setMissionsList(data.missions || []);
        return data.missions || [];
      }
    } catch {
      // ignore transient error
    }
    return [];
  };

  const handleSwitchMission = async (missionId: number) => {
    try {
      const res = await fetch(`${API_BASE}/api/missions/${missionId}`);
      if (!res.ok) return;
      const detail: MissionDetail = await res.json();
      setMission(detail);
      const firstQualified = detail.prospects.find((p) => p.status !== "REJECTED");
      if (firstQualified) {
        setSelectedProspectId(firstQualified.id);
        setRecipientEmail(
          firstQualified.verified_email ||
            firstQualified.sent_to_email ||
            "seshank@seshankailabs.com"
        );
      } else if (detail.prospects.length > 0) {
        setSelectedProspectId(detail.prospects[0].id);
      }
    } catch {
      // ignore
    }
  };

  const handleOpenLedger = async () => {
    setLedgerOpen(true);
    setLoadingLedger(true);
    try {
      const res = await fetch(`${API_BASE}/api/ledger`);
      if (res.ok) {
        const data = await res.json();
        setLedgerItems(data.items || []);
      }
    } finally {
      setLoadingLedger(false);
    }
  };

  useEffect(() => {
    fetch(`${API_BASE}/api/health`)
      .then((res) => setBackendOnline(res.ok))
      .catch(() => setBackendOnline(false));

    void refreshQuotas();

    void refreshMissionsList().then((list: MissionSummary[]) => {
      if (list.length > 0) {
        void handleSwitchMission(list[0].id);
      }
    });
  }, []);

  const handleCsvFile = async (file: File) => {
    setUploadingCsv(true);
    setDeployError(null);
    try {
      const formData = new FormData();
      formData.append("file", file);
      const res = await fetch(`${API_BASE}/api/upload-csv`, {
        method: "POST",
        body: formData,
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || `HTTP ${res.status}`);
      }
      const data = await res.json();
      setStagedLeads(data.leads);
      setCsvMeta({
        schema: data.schema_detected,
        count: data.total_rows,
        filename: file.name,
      });
    } catch (err) {
      setDeployError(
        `CSV upload failed: ${err instanceof Error ? err.message : "Unknown error"}`
      );
    } finally {
      setUploadingCsv(false);
    }
  };

  const handleExtractIcp = async () => {
    if (!clientUrl.trim()) return;
    setExtractingIcp(true);
    setDeployError(null);
    try {
      const res = await fetch(`${API_BASE}/api/extract-icp`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ client_url: clientUrl.trim() }),
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || `HTTP ${res.status}`);
      }
      const data = await res.json();
      if (data.icp_description) {
        setIcpDescription(data.icp_description);
      }
    } catch (err) {
      setDeployError(
        `ICP extraction failed: ${err instanceof Error ? err.message : "Unknown error"}`
      );
    } finally {
      setExtractingIcp(false);
    }
  };

  const handleLoadPresets = async () => {
    setLoadingPresets(true);
    setDeployError(null);
    try {
      const res = await fetch(`${API_BASE}/api/preset-targets`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data: { targets: PresetTarget[] } = await res.json();
      const top5 = data.targets.slice(0, 5).map((t) => t.company_name);
      setTargetCompaniesText(top5.join("\n"));
    } catch (err) {
      setDeployError(
        `Failed to load preset targets: ${err instanceof Error ? err.message : "Unknown error"}`
      );
    } finally {
      setLoadingPresets(false);
    }
  };

  const handleLaunchMission = async (e: React.FormEvent) => {
    e.preventDefault();
    const targets = targetCompaniesText
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean);
    const excluded = excludedCompaniesText
      .split(/[\n,]+/)
      .map((s) => s.trim())
      .filter(Boolean);

    if (!clientUrl.trim() || (targets.length === 0 && !stagedLeads?.length)) {
      setDeployError(
        "Provide a Client Website URL and either Target Companies or an uploaded CSV."
      );
      return;
    }

    setLaunching(true);
    setStoppingMission(false);
    stopRequestedRef.current = false;
    setDeployError(null);
    setJobProgress(null);

    try {
      const res = await fetch(`${API_BASE}/api/run-mission`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          client_url: clientUrl.trim(),
          client_name: clientUrl.trim(),
          icp_description: icpDescription.trim(),
          target_companies: stagedLeads ? [] : targets,
          staged_leads: stagedLeads,
          excluded_companies: excluded,
          max_deep_research: maxDeepResearch,
          use_jev_prefilter: useJevPrefilter,
          booking_link: bookingLink.trim() || "https://cal.com/seshank-ai-labs/15min",
        }),
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || `HTTP ${res.status}`);
      }
      const { mission_id } = await res.json();
      setActiveMissionId(mission_id);

      // Poll live mission status
      let done = false;
      while (!done && !stopRequestedRef.current) {
        await new Promise((r) => setTimeout(r, 1500));
        if (stopRequestedRef.current) break;
        const statusRes = await fetch(`${API_BASE}/api/missions/${mission_id}/status`);
        if (!statusRes.ok) throw new Error(`Status poll failed: HTTP ${statusRes.status}`);
        const statusData = await statusRes.json();
        setJobProgress(statusData);
        if (statusData.quotas) setQuotas(statusData.quotas);

        if (["completed", "halted_budget", "failed", "cancelled"].includes(statusData.status)) {
          done = true;
          if (statusData.status === "failed" && statusData.error_message) {
            setDeployError(`Mission failed: ${statusData.error_message}`);
          } else if (statusData.status === "halted_budget") {
            setDeployError(
              `Mission hit MAX_MISSION_COST_USD budget cap ($${statusData.estimated_cost_usd.toFixed(4)}). Partial results saved.`
            );
          } else if (statusData.status === "cancelled") {
            setDeployError(
              `Mission stopped by user ($${statusData.estimated_cost_usd.toFixed(4)} spent). Partial results saved.`
            );
          }
          const detailRes = await fetch(`${API_BASE}/api/missions/${mission_id}`);
          if (detailRes.ok) {
            const detail: MissionDetail = await detailRes.json();
            setMission(detail);
            const firstQualified = detail.prospects.find((p) => p.status !== "REJECTED");
            if (firstQualified) {
              setSelectedProspectId(firstQualified.id);
              if (firstQualified.verified_email) setRecipientEmail(firstQualified.verified_email);
            }
            if (statusData.status === "completed" || statusData.status === "halted_budget") {
              setActiveTab("intel");
            }
          }
        }
      }
    } catch (err) {
      setDeployError(
        `Mission failed: ${err instanceof Error ? err.message : "Unknown error"}`
      );
    } finally {
      setLaunching(false);
      setStoppingMission(false);
      setActiveMissionId(null);
      void refreshQuotas();
      void refreshMissionsList();
    }
  };

  const handleStopMission = async () => {
    const targetId = activeMissionId ?? mission?.id;
    if (!targetId) return;
    setStoppingMission(true);
    stopRequestedRef.current = true;
    try {
      const res = await fetch(`${API_BASE}/api/missions/${targetId}/cancel`, {
        method: "POST",
      });
      if (res.ok) {
        const statusData = await res.json();
        setJobProgress(statusData);
        if (statusData.quotas) setQuotas(statusData.quotas);
      }
      const detailRes = await fetch(`${API_BASE}/api/missions/${targetId}`);
      if (detailRes.ok) {
        const detail: MissionDetail = await detailRes.json();
        setMission(detail);
      }
      setDeployError("Mission stopped by user. Any completed prospects were saved.");
    } catch (err) {
      setDeployError(
        `Stop failed: ${err instanceof Error ? err.message : "Unknown error"}`
      );
    } finally {
      setLaunching(false);
      setStoppingMission(false);
      setActiveMissionId(null);
      void refreshQuotas();
      void refreshMissionsList();
    }
  };

  const qualifiedProspects =
    mission?.prospects.filter((p) => p.status !== "REJECTED") ?? [];
  const rejectedProspects =
    mission?.prospects.filter((p) => p.status === "REJECTED") ?? [];

  const selectedProspect =
    qualifiedProspects.find((p) => p.id === selectedProspectId) ??
    qualifiedProspects[0] ??
    null;

  const selectProspect = (p: Prospect) => {
    setSelectedProspectId(p.id);
    setSendEmailError(null);
    if (p.verified_email) {
      setRecipientEmail(p.verified_email);
    } else if (p.sent_to_email) {
      setRecipientEmail(p.sent_to_email);
    }
  };

  const updateSelectedProspectField = (field: keyof Prospect, value: string) => {
    if (!mission || !selectedProspect) return;
    setMission({
      ...mission,
      prospects: mission.prospects.map((p) =>
        p.id === selectedProspect.id ? { ...p, [field]: value } : p
      ),
    });
  };

  const handleToggleApprove = async (prospect: Prospect) => {
    setApprovingId(prospect.id);
    try {
      const res = await fetch(`${API_BASE}/api/prospects/${prospect.id}/approve`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ approved: !prospect.approved }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const updated: Prospect = await res.json();
      setMission((prev) =>
        prev
          ? {
              ...prev,
              prospects: prev.prospects.map((p) =>
                p.id === updated.id ? { ...p, approved: updated.approved } : p
              ),
            }
          : prev
      );
    } finally {
      setApprovingId(null);
    }
  };

  const handleMarkDnc = async (prospect: Prospect) => {
    const res = await fetch(`${API_BASE}/api/prospects/${prospect.id}/dnc`, {
      method: "PATCH",
    });
    if (!res.ok) return;
    const updated: Prospect = await res.json();
    setMission((prev) =>
      prev
        ? {
            ...prev,
            prospects: prev.prospects.map((p) =>
              p.id === updated.id ? { ...p, status: updated.status, approved: false } : p
            ),
          }
        : prev
    );
  };

  const handleEnrichEmail = async (prospect: Prospect) => {
    setEnrichingProspectId(prospect.id);
    setSendEmailError(null);
    try {
      const res = await fetch(`${API_BASE}/api/prospects/${prospect.id}/enrich-email`, {
        method: "POST",
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || `HTTP ${res.status}`);
      }
      const data = await res.json();
      if (data.quotas) setQuotas(data.quotas);
      if (data.prospect) {
        setMission((prev) =>
          prev
            ? {
                ...prev,
                prospects: prev.prospects.map((p) =>
                  p.id === data.prospect.id ? data.prospect : p
                ),
              }
            : prev
        );
      }
      if (data.verified_email) {
        setRecipientEmail(data.verified_email);
      } else if (data.error) {
        setSendEmailError(data.error);
      }
    } catch (err) {
      setSendEmailError(
        `Email enrichment failed: ${err instanceof Error ? err.message : "Unknown error"}`
      );
    } finally {
      setEnrichingProspectId(null);
    }
  };

  const handleCopyText = async (key: string, text: string) => {
    await navigator.clipboard.writeText(text);
    setCopiedKey(key);
    setTimeout(() => setCopiedKey(null), 1800);
  };

  const getActiveChannelText = (p: Prospect): string => {
    switch (activeChannel) {
      case "email_1":
        return `Subject: ${p.email_1_subject}\n\n${p.email_1_body}`;
      case "email_2":
        return p.email_2_followup;
      case "email_3":
        return p.email_3_breakup;
      case "linkedin_note":
        return p.linkedin_connection_note;
      case "linkedin_dm":
        return p.linkedin_dm_followup;
    }
  };

  const handleSendProspectEmail = async (prospect: Prospect) => {
    const toEmail = (recipientEmail || prospect.verified_email || prospect.sent_to_email || "").trim();
    if (!toEmail) {
      setSendEmailError("Enter a recipient email address before sending.");
      return;
    }
    const subject =
      activeChannel === "email_1"
        ? prospect.email_1_subject
        : `Re: ${prospect.email_1_subject}`;
    const body =
      activeChannel === "email_2"
        ? prospect.email_2_followup
        : activeChannel === "email_3"
        ? prospect.email_3_breakup
        : prospect.email_1_body;

    setSendingProspectId(prospect.id);
    setSendEmailError(null);
    try {
      const res = await fetch(`${API_BASE}/api/send-email`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          prospect_id: prospect.id,
          to_email: toEmail,
          subject,
          body,
        }),
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || `HTTP ${res.status}`);
      }
      const data = await res.json();
      setMission((prev) =>
        prev
          ? {
              ...prev,
              prospects: prev.prospects.map((p) =>
                p.id === prospect.id
                  ? {
                      ...p,
                      approved: true,
                      status: "SENT",
                      sent_to_email: toEmail,
                      sent_at: data.sent_at,
                    }
                  : p
              ),
            }
          : prev
      );
    } catch (err) {
      setSendEmailError(
        `SMTP send failed: ${err instanceof Error ? err.message : "Unknown error"}`
      );
    } finally {
      setSendingProspectId(null);
    }
  };

  const runTriage = async (
    textToTriage: string,
    pName?: string,
    cName?: string
  ) => {
    if (!textToTriage.trim()) return;
    setTriaging(true);
    setTriageError(null);
    try {
      const res = await fetch(`${API_BASE}/api/triage-reply`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          reply_text: textToTriage,
          prospect_name: pName ?? triageProspectName,
          company_name: cName ?? triageCompanyName,
          booking_link: bookingLink.trim() || "https://cal.com/seshank-ai-labs/15min",
        }),
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || `HTTP ${res.status}`);
      }
      const data: TriageResult = await res.json();
      setTriageResult(data);
    } catch (err) {
      setTriageError(
        `Triage failed: ${err instanceof Error ? err.message : "Unknown error"}`
      );
    } finally {
      setTriaging(false);
    }
  };

  const handleDemoReply = (
    label: "Interested" | "Soft Objection" | "Referral" | "Out of Office"
  ) => {
    const sample = DEMO_REPLIES[label];
    setTriageProspectName(sample.prospect_name);
    setTriageCompanyName(sample.company_name);
    setReplyText(sample.reply_text);
    setReplyToMessageId(null);
    setReplySentOk(false);
    void runTriage(sample.reply_text, sample.prospect_name, sample.company_name);
  };

  const handleSyncHostingerInbox = async () => {
    setSyncingInbox(true);
    setTriageError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/inbox/sync?booking_link=${encodeURIComponent(
          bookingLink.trim() || "https://cal.com/seshank-ai-labs/15min"
        )}`
      );
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || `HTTP ${res.status}`);
      }
      const data: { messages: SyncedInboxMessage[] } = await res.json();
      setSyncedMessages(data.messages || []);
      if (data.messages?.length > 0) {
        const first = data.messages[0];
        setTriageProspectName(first.from_name);
        setTriageCompanyName(first.from_email);
        setReplyToEmail(first.from_email);
        setReplySubject(
          first.subject.toLowerCase().startsWith("re:")
            ? first.subject
            : `Re: ${first.subject}`
        );
        setReplyToMessageId(first.message_id || null);
        setReplyText(first.body || msgFallback(first.subject));
        if (first.triage) setTriageResult(first.triage);
        setReplySentOk(false);
      }
    } catch (err) {
      setTriageError(
        `Inbox sync failed: ${err instanceof Error ? err.message : "Unknown error"}`
      );
    } finally {
      setSyncingInbox(false);
    }
  };

  const msgFallback = (s: string) => s || "";

  const handleSendDraftedReply = async () => {
    if (!triageResult?.drafted_reply || !replyToEmail.trim()) return;
    setSendingReply(true);
    setTriageError(null);
    setReplySentOk(false);
    try {
      const res = await fetch(`${API_BASE}/api/send-email`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          prospect_id: null,
          to_email: replyToEmail.trim(),
          subject: replySubject.trim() || "Re: Following up",
          body: triageResult.drafted_reply,
          reply_to_message_id: replyToMessageId,
        }),
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || `HTTP ${res.status}`);
      }
      setReplySentOk(true);
    } catch (err) {
      setTriageError(
        `Reply send failed: ${err instanceof Error ? err.message : "Unknown error"}`
      );
    } finally {
      setSendingReply(false);
    }
  };

  const approvedCount =
    mission?.prospects.filter((p) => p.approved).length ?? 0;
  const tavilyUsed = quotas?.providers?.tavily?.used ?? 0;
  const tavilyCap = quotas?.providers?.tavily?.cap ?? 30;
  const serperUsed = quotas?.providers?.serper?.used ?? 0;
  const serperCap = quotas?.providers?.serper?.cap ?? 75;
  const apolloUsed = quotas?.providers?.apollo_match?.used ?? 0;
  const apolloCap = quotas?.providers?.apollo_match?.cap ?? 10;
  const apolloRemaining = quotas?.providers?.apollo_match?.remaining ?? 10;

  return (
    <div className="min-h-screen bg-[#09090B] text-zinc-100 flex flex-col">
      {/* Top Bar */}
      <header className="border-b border-[#27272A] bg-[#111114]/90 backdrop-blur sticky top-0 z-20">
        <div className="max-w-7xl mx-auto px-6 py-3.5 flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="h-9 w-9 rounded-lg bg-[#D4AF37]/15 border border-[#D4AF37]/40 flex items-center justify-center">
              <Sparkles className="w-5 h-5 text-[#D4AF37]" />
            </div>
            <div>
              <h1 className="text-base font-semibold tracking-tight text-zinc-100">
                Seshank AI Labs{" "}
                <span className="text-[#D4AF37] font-mono">//</span> Autonomous
                B2B SDR
              </h1>
              <p className="text-xs text-zinc-400">
                4-Stage Funnel &bull; Quota Waterfall &bull; Deterministic Guardrails
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {/* Live Quota Pills */}
            <span className="px-2.5 py-1 rounded-full text-[11px] font-mono bg-[#09090B] border border-[#27272A] text-zinc-300">
              Tavily {tavilyUsed}/{tavilyCap}
            </span>
            <span className="px-2.5 py-1 rounded-full text-[11px] font-mono bg-[#09090B] border border-[#27272A] text-zinc-300">
              Serper {serperUsed}/{serperCap}
            </span>
            <span className="px-2.5 py-1 rounded-full text-[11px] font-mono bg-[#09090B] border border-[#27272A] text-[#D4AF37]">
              Apollo {apolloUsed}/{apolloCap}
            </span>
            <span className="px-2.5 py-1 rounded-full text-[11px] font-mono bg-[#09090B] border border-[#27272A] text-[#10B981]">
              Cost ${(jobProgress?.estimated_cost_usd ?? quotas?.mesh_today_usd ?? 0).toFixed(4)}
            </span>

            <span
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border ${
                backendOnline
                  ? "bg-[#10B981]/10 text-[#10B981] border-[#10B981]/30"
                  : "bg-zinc-900 text-zinc-400 border-[#27272A]"
              }`}
            >
              <Activity className="w-3.5 h-3.5" />
              {backendOnline === null
                ? "Checking..."
                : backendOnline
                ? "API :8000"
                : "API Offline"}
            </span>

            {missionsList.length > 0 && (
              <div className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#09090B] border border-[#27272A]">
                <History className="w-3.5 h-3.5 text-[#D4AF37]" />
                <select
                  aria-label="Mission History"
                  value={mission?.id ?? ""}
                  onChange={(e) => {
                    const id = Number(e.target.value);
                    if (id) void handleSwitchMission(id);
                  }}
                  className="bg-transparent text-xs text-zinc-200 focus:outline-none max-w-[190px]"
                >
                  {missionsList.map((m) => (
                    <option key={m.id} value={m.id} className="bg-[#111114] text-zinc-100">
                      #{m.id} • {m.client_url.replace(/^https?:\/\//, "").replace(/\/$/, "")} ({m.prospect_count})
                    </option>
                  ))}
                </select>
              </div>
            )}

            {mission && (
              <>
                <a
                  href={`${API_BASE}/api/missions/${mission.id}/export-csv?scope=client`}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#10B981]/15 border border-[#10B981]/50 text-[#10B981] hover:bg-[#10B981]/25 transition"
                >
                  <FileSpreadsheet className="w-3.5 h-3.5" />
                  Client Sheet (.csv)
                </a>
                <a
                  href={`${API_BASE}/api/missions/${mission.id}/export-doc`}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#D4AF37]/15 border border-[#D4AF37]/50 text-[#D4AF37] hover:bg-[#D4AF37]/25 transition"
                >
                  <FileText className="w-3.5 h-3.5" />
                  Client Report (.docx)
                </a>
                <a
                  href={`${API_BASE}/api/missions/${mission.id}/export-csv?scope=all`}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] border border-[#27272A] text-zinc-200 hover:border-zinc-500 transition"
                >
                  <Download className="w-3.5 h-3.5" />
                  Download Full CSV
                </a>
                <a
                  href={`${API_BASE}/api/missions/${mission.id}/export-csv?scope=approved`}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#111114] border border-[#D4AF37]/50 text-[#D4AF37] hover:bg-[#D4AF37]/10 transition"
                >
                  <Download className="w-3.5 h-3.5" />
                  Download Approved CSV ({approvedCount})
                </a>
              </>
            )}

            <button
              type="button"
              onClick={() => void handleOpenLedger()}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] border border-[#10B981]/40 text-[#10B981] hover:bg-[#10B981]/10 transition"
            >
              <Database className="w-3.5 h-3.5" />
              Sent &amp; DNC Ledger
            </button>
          </div>
        </div>

        {/* 4-Tab Navigation */}
        <div className="max-w-7xl mx-auto px-6 flex gap-1 overflow-x-auto">
          {[
            { id: "deploy", label: "1. Deploy Mission", icon: Rocket },
            { id: "intel", label: "2. Account Intelligence", icon: Target },
            { id: "approval", label: "3. Outbound Approval Desk", icon: Mail },
            { id: "inbox", label: "4. AI Inbox Copilot", icon: Inbox },
          ].map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                onClick={() => setActiveTab(tab.id as TabId)}
                className={`inline-flex items-center gap-2 px-4 py-2.5 text-sm font-medium border-b-2 transition whitespace-nowrap ${
                  active
                    ? "border-[#D4AF37] text-[#D4AF37]"
                    : "border-transparent text-zinc-400 hover:text-zinc-200"
                }`}
              >
                <Icon className="w-4 h-4" />
                {tab.label}
              </button>
            );
          })}
        </div>
      </header>

      {/* Main Content */}
      <main className="flex-1 max-w-7xl w-full mx-auto px-6 py-8">
        {/* TAB 1: DEPLOY MISSION */}
        {activeTab === "deploy" && (
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            <form
              onSubmit={handleLaunchMission}
              className="lg:col-span-2 bg-[#111114] border border-[#27272A] rounded-xl p-6 space-y-5"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-lg font-semibold text-zinc-100">
                    Deploy 4-Stage Autonomous SDR Mission
                  </h2>
                  <p className="text-xs text-zinc-400 mt-0.5">
                    Stage 0 Sieve &rarr; Stage 1 Batch Triage &rarr; Stage 2 Waterfall Research &rarr; Stage 3 Writer
                  </p>
                </div>
                <button
                  type="button"
                  onClick={handleLoadPresets}
                  disabled={loadingPresets}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] border border-[#27272A] text-[#10B981] hover:border-[#10B981]/50 transition disabled:opacity-50"
                >
                  {loadingPresets ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Building2 className="w-3.5 h-3.5" />
                  )}
                  Load 5 Hiring US B2B Companies
                </button>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div>
                  <label className="block text-xs font-medium text-zinc-300 mb-1.5">
                    Client Website URL
                  </label>
                  <div className="flex gap-2">
                    <input
                      type="text"
                      value={clientUrl}
                      onChange={(e) => setClientUrl(e.target.value)}
                      placeholder="https://seshankailabs.com/"
                      className="flex-1 min-w-0 rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm text-zinc-100 focus:outline-none focus:border-[#D4AF37]"
                    />
                    <button
                      type="button"
                      disabled={extractingIcp || !clientUrl.trim()}
                      onClick={handleExtractIcp}
                      className="shrink-0 inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-medium bg-[#09090B] border border-[#D4AF37]/50 text-[#D4AF37] hover:bg-[#D4AF37]/10 transition disabled:opacity-50"
                    >
                      {extractingIcp ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <Sparkles className="w-3.5 h-3.5" />
                      )}
                      {extractingIcp ? "Extracting..." : "Extract ICP"}
                    </button>
                  </div>
                </div>
                <div>
                  <label className="block text-xs font-medium text-zinc-300 mb-1.5">
                    Booking Link
                  </label>
                  <input
                    type="text"
                    value={bookingLink}
                    onChange={(e) => setBookingLink(e.target.value)}
                    placeholder="https://cal.com/seshank-ai-labs/15min"
                    className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm text-zinc-100 focus:outline-none focus:border-[#D4AF37]"
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
                <div className="md:col-span-3">
                  <label className="block text-xs font-medium text-zinc-300 mb-1.5">
                    ICP Description
                  </label>
                  <input
                    type="text"
                    value={icpDescription}
                    onChange={(e) => setIcpDescription(e.target.value)}
                    placeholder="Describe target size, tools, and pain points..."
                    className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm text-zinc-100 focus:outline-none focus:border-[#D4AF37]"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-zinc-300 mb-1.5">
                    Max Deep Research Cap
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={100}
                    value={maxDeepResearch}
                    onChange={(e) =>
                      setMaxDeepResearch(Math.max(1, Math.min(100, Number(e.target.value) || 20)))
                    }
                    className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm font-mono text-zinc-100 focus:outline-none focus:border-[#D4AF37]"
                  />
                </div>
              </div>

              {/* CSV Drag and Drop Upload */}
              <div>
                <div className="flex items-center justify-between mb-1.5">
                  <label className="text-xs font-medium text-zinc-300">
                    CSV Batch Upload (PhantomBuster Jobs, Sales Nav Leads, or MidEast CSV)
                  </label>
                  {csvMeta && (
                    <button
                      type="button"
                      onClick={() => {
                        setStagedLeads(null);
                        setCsvMeta(null);
                      }}
                      className="text-[11px] text-red-400 hover:underline"
                    >
                      Clear CSV
                    </button>
                  )}
                </div>
                <label
                  onDragOver={(e) => {
                    e.preventDefault();
                    setIsDraggingCsv(true);
                  }}
                  onDragLeave={() => setIsDraggingCsv(false)}
                  onDrop={(e) => {
                    e.preventDefault();
                    setIsDraggingCsv(false);
                    const file = e.dataTransfer.files?.[0];
                    if (file) void handleCsvFile(file);
                  }}
                  className={`flex flex-col items-center justify-center rounded-lg border border-dashed px-4 py-4 cursor-pointer transition ${
                    isDraggingCsv
                      ? "border-[#D4AF37] bg-[#D4AF37]/10"
                      : "border-[#27272A] bg-[#09090B] hover:border-zinc-500"
                  }`}
                >
                  <input
                    type="file"
                    accept=".csv"
                    className="hidden"
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      if (file) void handleCsvFile(file);
                    }}
                  />
                  {uploadingCsv ? (
                    <div className="flex items-center gap-2 text-xs text-[#D4AF37]">
                      <Loader2 className="w-4 h-4 animate-spin" />
                      Detecting CSV schema...
                    </div>
                  ) : csvMeta ? (
                    <div className="flex items-center gap-2 text-xs text-[#10B981]">
                      <FileSpreadsheet className="w-4 h-4" />
                      <span>
                        Loaded <strong>{csvMeta.filename}</strong> ({csvMeta.count} rows &bull; schema:{" "}
                        <code className="font-mono">{csvMeta.schema}</code>)
                      </span>
                    </div>
                  ) : (
                    <div className="flex items-center gap-2 text-xs text-zinc-400">
                      <Upload className="w-4 h-4 text-[#D4AF37]" />
                      Drag &amp; drop a `.csv` here or click to browse (optional)
                    </div>
                  )}
                </label>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div>
                  <label className="block text-xs font-medium text-zinc-300 mb-1.5">
                    Target Companies / URLs (one per line)
                  </label>
                  <textarea
                    rows={4}
                    value={targetCompaniesText}
                    onChange={(e) => setTargetCompaniesText(e.target.value)}
                    disabled={Boolean(stagedLeads)}
                    placeholder={"Vic.ai\nBeyonk\nhttps://analyticsdepot.com/"}
                    className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm font-mono text-zinc-100 focus:outline-none focus:border-[#D4AF37] disabled:opacity-40"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-zinc-300 mb-1.5">
                    Excluded Companies / Competitor Keywords
                  </label>
                  <textarea
                    rows={4}
                    value={excludedCompaniesText}
                    onChange={(e) => setExcludedCompaniesText(e.target.value)}
                    placeholder={"Existing Client Inc\nCompetitorBI\ndemandDrive"}
                    className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm font-mono text-zinc-100 focus:outline-none focus:border-[#D4AF37]"
                  />
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2.5">
                <label className="inline-flex items-center gap-2 text-xs text-zinc-200 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={useJevPrefilter}
                    onChange={(e) => setUseJevPrefilter(e.target.checked)}
                    className="rounded border-[#27272A] accent-[#D4AF37]"
                  />
                  <span>
                    Use Jev Pre-Filter (<code className="font-mono text-[#D4AF37]">typesafe/jev-1.13</code>)
                  </span>
                </label>
                <span className="text-[11px] text-zinc-400">
                  Auto-triggers at &ge;100 leads or when checked
                </span>
              </div>

              {deployError && (
                <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-300">
                  {deployError}
                </div>
              )}

              {launching && (
                <div className="rounded-lg border border-[#D4AF37]/30 bg-[#09090B] p-4 space-y-2">
                  <div className="flex items-center justify-between text-xs font-medium text-[#D4AF37]">
                    <span className="inline-flex items-center gap-2">
                      <Loader2 className="w-4 h-4 animate-spin" />
                      Stage: <code className="font-mono">{jobProgress?.stage || "initializing"}</code>
                    </span>
                    <span className="font-mono text-zinc-300">
                      {jobProgress
                        ? `${jobProgress.processed}/${jobProgress.total} ${
                            jobProgress.stage === "stage1_batch_triage" ? "triaged" : "deep"
                          } • ${jobProgress.rejected_count} filtered • $${jobProgress.estimated_cost_usd.toFixed(4)}`
                        : "Starting..."}
                    </span>
                  </div>
                  <div className="w-full bg-zinc-800 h-1.5 rounded-full overflow-hidden">
                    <div
                      className="bg-[#D4AF37] h-full transition-all duration-500"
                      style={{
                        width:
                          jobProgress && jobProgress.total > 0
                            ? `${Math.min(100, Math.round((jobProgress.processed / jobProgress.total) * 100))}%`
                            : "20%",
                      }}
                    />
                  </div>
                </div>
              )}

              <div className="flex flex-col sm:flex-row gap-3">
                <button
                  type="submit"
                  disabled={launching}
                  className="flex-1 inline-flex items-center justify-center gap-2 rounded-lg bg-[#D4AF37] text-[#09090B] font-semibold text-sm py-2.5 px-4 hover:bg-[#c5a030] transition disabled:opacity-60"
                >
                  {launching ? (
                    <Loader2 className="w-4 h-4 animate-spin" />
                  ) : (
                    <Rocket className="w-4 h-4" />
                  )}
                  {launching ? "Running 4-Stage Async Funnel..." : "Launch AI SDR Employee"}
                </button>

                {launching && (
                  <button
                    type="button"
                    disabled={stoppingMission}
                    onClick={handleStopMission}
                    className="inline-flex items-center justify-center gap-2 rounded-lg bg-red-600/90 text-white font-semibold text-sm py-2.5 px-5 hover:bg-red-500 transition disabled:opacity-60"
                  >
                    {stoppingMission ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <Square className="w-4 h-4 fill-current" />
                    )}
                    {stoppingMission ? "Stopping..." : "Stop Mission"}
                  </button>
                )}
              </div>
            </form>

            {/* Mission DNA Sidebar */}
            <aside className="bg-[#111114] border border-[#27272A] rounded-xl p-6 space-y-4">
              <h3 className="text-sm font-semibold text-zinc-100 flex items-center gap-2">
                <Sparkles className="w-4 h-4 text-[#D4AF37]" />
                Latest Mission Summary
              </h3>
              {mission ? (
                <div className="space-y-3 text-xs">
                  <div className="p-3 rounded-lg bg-[#09090B] border border-[#27272A]">
                    <div className="text-zinc-400">Client URL</div>
                    <div className="text-zinc-100 font-medium truncate mt-0.5">
                      {mission.client_url}
                    </div>
                  </div>
                  <div className="p-3 rounded-lg bg-[#09090B] border border-[#27272A]">
                    <div className="text-zinc-400">Product Summary</div>
                    <div className="text-zinc-200 mt-1 leading-relaxed">
                      {mission.client_dna.product_summary || "Pending extraction..."}
                    </div>
                  </div>
                  <div className="p-3 rounded-lg bg-[#09090B] border border-[#27272A]">
                    <div className="text-zinc-400 mb-1">Target Buyer Titles</div>
                    <div className="flex flex-wrap gap-1.5">
                      {(mission.client_dna.target_buyer_titles || []).map((title) => (
                        <span
                          key={title}
                          className="px-2 py-0.5 rounded bg-[#10B981]/10 text-[#10B981] border border-[#10B981]/30"
                        >
                          {title}
                        </span>
                      ))}
                    </div>
                  </div>
                </div>
              ) : (
                <p className="text-xs text-zinc-400 leading-relaxed">
                  No mission loaded yet. Upload a CSV or load presets and click{" "}
                  <span className="text-[#D4AF37]">Launch AI SDR Employee</span>.
                </p>
              )}
            </aside>
          </div>
        )}

        {/* TAB 2: ACCOUNT INTELLIGENCE */}
        {activeTab === "intel" && (
          <div className="space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-lg font-semibold text-zinc-100">
                  Account Intelligence
                </h2>
                <p className="text-xs text-zinc-400">
                  4-subscore rubric, grounded buying triggers, and competitor exclusions
                </p>
              </div>
              {mission && (
                <div className="flex items-center gap-2">
                  <span className="px-3 py-1 rounded-full text-xs font-medium bg-[#10B981]/10 text-[#10B981] border border-[#10B981]/30">
                    {qualifiedProspects.length} Tier-1 Qualified
                  </span>
                  <span className="px-3 py-1 rounded-full text-xs font-medium bg-red-500/10 text-red-300 border border-red-500/30">
                    {mission.job?.rejected_count ?? rejectedProspects.length} Rejected / Competitor
                  </span>
                </div>
              )}
            </div>

            {!mission || mission.prospects.length === 0 ? (
              <div className="bg-[#111114] border border-[#27272A] rounded-xl p-10 text-center text-sm text-zinc-400">
                No researched accounts yet. Deploy a mission in Tab 1 first.
              </div>
            ) : (
              <>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
                  {qualifiedProspects.map((p) => (
                    <div
                      key={p.id}
                      className="bg-[#111114] border border-[#27272A] rounded-xl p-5 space-y-4 hover:border-[#D4AF37]/40 transition"
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div>
                          <h3 className="text-base font-semibold text-zinc-100">
                            {p.company_name}
                          </h3>
                          <p className="text-xs font-mono text-zinc-400">
                            {p.domain || "domain pending"}
                          </p>
                        </div>
                        <span className="px-2.5 py-1 rounded-full text-xs font-semibold bg-[#10B981]/15 text-[#10B981] border border-[#10B981]/30">
                          ICP Fit: {p.icp_fit_score}/10
                        </span>
                      </div>

                      {/* 4 Sub-score Pills */}
                      <div className="grid grid-cols-4 gap-1.5 text-[11px] font-mono">
                        <div className="p-1.5 rounded bg-[#09090B] border border-[#27272A] text-center">
                          <div className="text-zinc-500">Profile</div>
                          <div className="text-zinc-100">{p.profile_fit}/2</div>
                        </div>
                        <div className="p-1.5 rounded bg-[#09090B] border border-[#27272A] text-center">
                          <div className="text-zinc-500">Stack</div>
                          <div className="text-zinc-100">{p.stack_or_need_fit}/3</div>
                        </div>
                        <div className="p-1.5 rounded bg-[#09090B] border border-[#27272A] text-center">
                          <div className="text-zinc-500">Signal</div>
                          <div className="text-zinc-100">{p.buying_signal}/3</div>
                        </div>
                        <div className="p-1.5 rounded bg-[#09090B] border border-[#27272A] text-center">
                          <div className="text-zinc-500">Reach</div>
                          <div className="text-zinc-100">{p.reachability}/2</div>
                        </div>
                      </div>

                      <div className="space-y-2.5 text-xs">
                        {p.why_this_lead && (
                          <div className="p-3 rounded-lg bg-[#09090B] border border-[#27272A]">
                            <div className="text-[#10B981] font-medium mb-1">
                              Evidence (Why This Lead)
                            </div>
                            <p className="text-zinc-200 leading-relaxed">
                              {p.why_this_lead}
                            </p>
                          </div>
                        )}

                        <div className="p-3 rounded-lg bg-[#09090B] border border-[#27272A]">
                          <div className="flex items-center justify-between mb-1">
                            <span className="text-[#D4AF37] font-medium">
                              Verified Buying Trigger
                            </span>
                            {p.unverified_trigger && (
                              <span className="inline-flex items-center gap-1 text-[10px] text-amber-300">
                                <AlertTriangle className="w-3 h-3" />
                                Unverified URL
                              </span>
                            )}
                          </div>
                          <p className="text-zinc-200 leading-relaxed">
                            {p.verified_buying_trigger}
                          </p>
                          {p.trigger_source_url && (
                            <a
                              href={p.trigger_source_url}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 text-[#10B981] hover:underline mt-1.5"
                            >
                              Source Link <ExternalLink className="w-3 h-3" />
                            </a>
                          )}
                        </div>

                        <div className="p-3 rounded-lg bg-[#09090B] border border-[#27272A]">
                          <div className="text-zinc-400 font-medium mb-1">
                            Likely Pain Point
                          </div>
                          <p className="text-zinc-200 leading-relaxed">
                            {p.likely_pain_point}
                          </p>
                        </div>

                        <div className="flex items-center justify-between pt-1">
                          <span className="inline-flex items-center gap-1.5 text-zinc-300">
                            <UserCheck className="w-3.5 h-3.5 text-[#D4AF37]" />
                            Target Buyer:{" "}
                            <strong className="text-zinc-100">
                              {p.target_persona_title}
                            </strong>
                          </span>
                          <button
                            onClick={() => {
                              selectProspect(p);
                              setActiveTab("approval");
                            }}
                            className="text-xs font-medium text-[#D4AF37] hover:underline"
                          >
                            Open Sequence &rarr;
                          </button>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>

                {rejectedProspects.length > 0 && (
                  <div className="bg-[#111114] border border-[#27272A] rounded-xl p-5 space-y-3">
                    <div className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
                      Filtered Out / Rejected in Funnel ({rejectedProspects.length})
                    </div>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-xs">
                      {rejectedProspects.map((r) => (
                        <div
                          key={r.id}
                          className="p-2.5 rounded-lg bg-[#09090B] border border-[#27272A] flex items-center justify-between gap-2"
                        >
                          <div className="min-w-0">
                            <span className="font-medium text-zinc-200">
                              {r.company_name}
                            </span>
                            <p className="text-zinc-400 truncate">
                              {r.disqualified_reason || r.why_this_lead}
                            </p>
                          </div>
                          <span className="shrink-0 px-2 py-0.5 rounded bg-red-500/10 text-red-300 border border-red-500/30 font-mono">
                            {r.is_competitor ? "COMPETITOR" : `${r.icp_fit_score}/10`}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        )}

        {/* TAB 3: OUTBOUND APPROVAL DESK */}
        {activeTab === "approval" && (
          <div className="space-y-4">
            {!mission || qualifiedProspects.length === 0 ? (
              <div className="bg-[#111114] border border-[#27272A] rounded-xl p-10 text-center text-sm text-zinc-400">
                No qualified sequences generated yet. Deploy a mission in Tab 1 first.
              </div>
            ) : (
              <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
                {/* Left Company Selector */}
                <div className="lg:col-span-4 bg-[#111114] border border-[#27272A] rounded-xl p-4 space-y-2 h-fit">
                  <div className="text-xs font-semibold uppercase tracking-wider text-zinc-400 px-2 pb-1">
                    Tier-1 Accounts ({qualifiedProspects.length})
                  </div>
                  {qualifiedProspects.map((p) => {
                    const isSelected = selectedProspect?.id === p.id;
                    return (
                      <button
                        key={p.id}
                        onClick={() => selectProspect(p)}
                        className={`w-full text-left p-3 rounded-lg border transition flex items-center justify-between gap-2 ${
                          isSelected
                            ? "bg-[#09090B] border-[#D4AF37]"
                            : "bg-transparent border-[#27272A] hover:border-zinc-600"
                        }`}
                      >
                        <div className="min-w-0">
                          <div className="text-sm font-medium text-zinc-100 truncate">
                            {p.company_name}
                          </div>
                          <div className="text-xs text-zinc-400 truncate">
                            {p.contact_name ? `${p.contact_name} • ` : ""}
                            {p.target_persona_title}
                          </div>
                        </div>
                        {p.status === "SENT" ? (
                          <span className="shrink-0 inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-[#10B981]/20 text-[#10B981] border border-[#10B981]/40">
                            <CheckCircle2 className="w-3 h-3" />
                            Sent
                          </span>
                        ) : p.status === "DNC" ? (
                          <span className="shrink-0 px-2 py-0.5 rounded-full text-[11px] font-medium bg-red-500/15 text-red-300 border border-red-500/30">
                            DNC
                          </span>
                        ) : p.approved ? (
                          <span className="shrink-0 inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-[#10B981]/15 text-[#10B981] border border-[#10B981]/30">
                            <CheckCircle2 className="w-3 h-3" />
                            Approved
                          </span>
                        ) : (
                          <span className="shrink-0 text-[11px] font-mono text-zinc-400">
                            {p.icp_fit_score}/10
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>

                {/* Right Editable Sequence Desk */}
                {selectedProspect && (
                  <div className="lg:col-span-8 bg-[#111114] border border-[#27272A] rounded-xl p-6 space-y-5">
                    <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#27272A] pb-4">
                      <div>
                        <div className="flex items-center gap-2">
                          <h3 className="text-base font-semibold text-zinc-100">
                            {selectedProspect.company_name} &mdash;{" "}
                            <span className="text-[#D4AF37]">
                              {selectedProspect.contact_name || selectedProspect.target_persona_title}
                            </span>
                          </h3>
                          <span
                            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium border ${
                              selectedProspect.compliance_passed
                                ? "bg-[#10B981]/10 text-[#10B981] border-[#10B981]/30"
                                : "bg-amber-500/10 text-amber-300 border-amber-500/30"
                            }`}
                          >
                            <ShieldCheck className="w-3 h-3" />
                            {selectedProspect.compliance_passed
                              ? "Compliance Passed"
                              : "Review Copy"}
                          </span>
                        </div>
                        <p className="text-xs text-zinc-400 mt-0.5">
                          Trigger: {selectedProspect.verified_buying_trigger}
                        </p>
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        {selectedProspect.status === "SENT" && (
                          <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-semibold bg-[#10B981]/20 text-[#10B981] border border-[#10B981]/40">
                            <CheckCircle2 className="w-3.5 h-3.5" />
                            Sent
                          </span>
                        )}

                        <button
                          type="button"
                          onClick={() =>
                            handleCopyText(
                              activeChannel,
                              getActiveChannelText(selectedProspect)
                            )
                          }
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] border border-[#27272A] text-zinc-200 hover:border-zinc-500 transition"
                        >
                          <Copy className="w-3.5 h-3.5" />
                          {copiedKey === activeChannel ? "Copied!" : "Copy"}
                        </button>

                        <button
                          type="button"
                          disabled={approvingId === selectedProspect.id}
                          onClick={() => handleToggleApprove(selectedProspect)}
                          className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold transition ${
                            selectedProspect.approved
                              ? "bg-[#10B981] text-[#09090B]"
                              : "bg-[#D4AF37] text-[#09090B] hover:bg-[#c5a030]"
                          }`}
                        >
                          <CheckCircle2 className="w-3.5 h-3.5" />
                          {selectedProspect.approved
                            ? "Approved & Queued"
                            : "Approve & Queue"}
                        </button>

                        <button
                          type="button"
                          disabled={sendingProspectId === selectedProspect.id}
                          onClick={() => handleSendProspectEmail(selectedProspect)}
                          className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-[#10B981] text-[#09090B] hover:bg-[#0ea572] transition disabled:opacity-60"
                        >
                          {sendingProspectId === selectedProspect.id ? (
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          ) : (
                            <Send className="w-3.5 h-3.5" />
                          )}
                          {sendingProspectId === selectedProspect.id
                            ? "Sending..."
                            : "Send via Hostinger SMTP"}
                        </button>

                        <button
                          type="button"
                          onClick={() => handleMarkDnc(selectedProspect)}
                          title="Mark Do Not Contact"
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] border border-red-500/30 text-red-300 hover:bg-red-500/10 transition"
                        >
                          <Ban className="w-3.5 h-3.5" />
                          DNC
                        </button>
                      </div>
                    </div>

                    {/* Recipient Email + Apollo Find Email Button */}
                    <div className="flex flex-col sm:flex-row sm:items-center gap-2 bg-[#09090B] border border-[#27272A] rounded-lg p-3">
                      <label className="text-xs font-medium text-zinc-400 shrink-0">
                        Recipient Email:
                      </label>
                      <input
                        type="email"
                        value={recipientEmail}
                        onChange={(e) => setRecipientEmail(e.target.value)}
                        placeholder="prospect@company.com"
                        className="flex-1 bg-transparent text-sm text-zinc-100 focus:outline-none"
                      />
                      {selectedProspect.email_verification_status && (
                        <span className="px-2 py-0.5 rounded text-[10px] font-mono bg-[#10B981]/10 text-[#10B981] border border-[#10B981]/30">
                          {selectedProspect.email_verification_status}
                        </span>
                      )}
                      <button
                        type="button"
                        disabled={enrichingProspectId === selectedProspect.id}
                        onClick={() => handleEnrichEmail(selectedProspect)}
                        className="inline-flex items-center gap-1.5 px-3 py-1 rounded-md text-xs font-medium bg-[#111114] border border-[#D4AF37]/50 text-[#D4AF37] hover:bg-[#D4AF37]/10 transition disabled:opacity-50"
                      >
                        {enrichingProspectId === selectedProspect.id ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Search className="w-3.5 h-3.5" />
                        )}
                        Find Email (Apollo &rarr; GetProspect &bull; {apolloRemaining}/{apolloCap} Apollo left)
                      </button>
                    </div>

                    {sendEmailError && (
                      <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-300">
                        {sendEmailError}
                      </div>
                    )}

                    {/* Channel Sub-tabs */}
                    <div className="flex flex-wrap gap-2">
                      {(
                        [
                          { id: "email_1", label: "Email 1" },
                          { id: "email_2", label: "Email 2" },
                          { id: "email_3", label: "Email 3" },
                          { id: "linkedin_note", label: "LinkedIn Note" },
                          { id: "linkedin_dm", label: "LinkedIn DM" },
                        ] as const
                      ).map((ch) => (
                        <button
                          key={ch.id}
                          type="button"
                          onClick={() => setActiveChannel(ch.id)}
                          className={`px-3 py-1.5 rounded-lg text-xs font-medium border transition ${
                            activeChannel === ch.id
                              ? "bg-[#D4AF37]/15 border-[#D4AF37] text-[#D4AF37]"
                              : "bg-[#09090B] border-[#27272A] text-zinc-400 hover:text-zinc-200"
                          }`}
                        >
                          {ch.label}
                        </button>
                      ))}
                    </div>

                    {/* Editable Fields */}
                    {activeChannel === "email_1" && (
                      <div className="space-y-3">
                        <div>
                          <label className="block text-xs text-zinc-400 mb-1">
                            Subject Line
                          </label>
                          <input
                            type="text"
                            value={selectedProspect.email_1_subject}
                            onChange={(e) =>
                              updateSelectedProspectField(
                                "email_1_subject",
                                e.target.value
                              )
                            }
                            className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm text-zinc-100 focus:outline-none focus:border-[#D4AF37]"
                          />
                        </div>
                        <div>
                          <label className="block text-xs text-zinc-400 mb-1">
                            Email 1 Body
                          </label>
                          <textarea
                            rows={7}
                            value={selectedProspect.email_1_body}
                            onChange={(e) =>
                              updateSelectedProspectField(
                                "email_1_body",
                                e.target.value
                              )
                            }
                            className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm text-zinc-100 leading-relaxed focus:outline-none focus:border-[#D4AF37]"
                          />
                        </div>
                      </div>
                    )}

                    {activeChannel === "email_2" && (
                      <div>
                        <label className="block text-xs text-zinc-400 mb-1">
                          Email 2 Follow-up
                        </label>
                        <textarea
                          rows={6}
                          value={selectedProspect.email_2_followup}
                          onChange={(e) =>
                            updateSelectedProspectField(
                              "email_2_followup",
                              e.target.value
                            )
                          }
                          className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm text-zinc-100 leading-relaxed focus:outline-none focus:border-[#D4AF37]"
                        />
                      </div>
                    )}

                    {activeChannel === "email_3" && (
                      <div>
                        <label className="block text-xs text-zinc-400 mb-1">
                          Email 3 Breakup
                        </label>
                        <textarea
                          rows={5}
                          value={selectedProspect.email_3_breakup}
                          onChange={(e) =>
                            updateSelectedProspectField(
                              "email_3_breakup",
                              e.target.value
                            )
                          }
                          className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm text-zinc-100 leading-relaxed focus:outline-none focus:border-[#D4AF37]"
                        />
                      </div>
                    )}

                    {activeChannel === "linkedin_note" && (
                      <div>
                        <div className="flex items-center justify-between mb-1">
                          <label className="text-xs text-zinc-400">
                            LinkedIn Connection Note
                          </label>
                          <span
                            className={`text-xs font-mono ${
                              selectedProspect.linkedin_connection_note.length >
                              280
                                ? "text-red-400"
                                : "text-[#10B981]"
                            }`}
                          >
                            {selectedProspect.linkedin_connection_note.length} /
                            280 chars
                          </span>
                        </div>
                        <textarea
                          rows={4}
                          value={selectedProspect.linkedin_connection_note}
                          onChange={(e) =>
                            updateSelectedProspectField(
                              "linkedin_connection_note",
                              e.target.value
                            )
                          }
                          className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm text-zinc-100 leading-relaxed focus:outline-none focus:border-[#D4AF37]"
                        />
                      </div>
                    )}

                    {activeChannel === "linkedin_dm" && (
                      <div>
                        <div className="flex items-center justify-between mb-1">
                          <label className="text-xs text-zinc-400">
                            LinkedIn DM Follow-up
                          </label>
                          <span
                            className={`text-xs font-mono ${
                              selectedProspect.linkedin_dm_followup.length > 350
                                ? "text-red-400"
                                : "text-[#10B981]"
                            }`}
                          >
                            {selectedProspect.linkedin_dm_followup.length} / 350
                            chars
                          </span>
                        </div>
                        <textarea
                          rows={5}
                          value={selectedProspect.linkedin_dm_followup}
                          onChange={(e) =>
                            updateSelectedProspectField(
                              "linkedin_dm_followup",
                              e.target.value
                            )
                          }
                          className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm text-zinc-100 leading-relaxed focus:outline-none focus:border-[#D4AF37]"
                        />
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* TAB 4: AI INBOX COPILOT */}
        {activeTab === "inbox" && (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            <div className="bg-[#111114] border border-[#27272A] rounded-xl p-6 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-lg font-semibold text-zinc-100">
                    Inbound Reply Triage
                  </h2>
                  <p className="text-xs text-zinc-400 mt-0.5">
                    Sync live Hostinger IMAP replies or test with demo presets
                  </p>
                </div>
                <button
                  type="button"
                  disabled={syncingInbox}
                  onClick={handleSyncHostingerInbox}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] border border-[#10B981]/50 text-[#10B981] hover:bg-[#10B981]/10 transition disabled:opacity-50"
                >
                  {syncingInbox ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Inbox className="w-3.5 h-3.5" />
                  )}
                  {syncingInbox ? "Syncing IMAP..." : "Sync Hostinger Inbox"}
                </button>
              </div>

              {syncedMessages.length > 0 && (
                <div className="space-y-1.5 bg-[#09090B] border border-[#27272A] rounded-lg p-3">
                  <div className="text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
                    Synced Unread Replies ({syncedMessages.length})
                  </div>
                  <div className="max-h-36 overflow-y-auto space-y-1">
                    {syncedMessages.map((msg, idx) => (
                      <button
                        key={`${msg.message_id}-${idx}`}
                        type="button"
                        onClick={() => {
                          setTriageProspectName(msg.from_name);
                          setTriageCompanyName(msg.from_email);
                          setReplyToEmail(msg.from_email);
                          setReplySubject(
                            msg.subject.toLowerCase().startsWith("re:")
                              ? msg.subject
                              : `Re: ${msg.subject}`
                          );
                          setReplyToMessageId(msg.message_id || null);
                          setReplyText(msg.body || msg.subject);
                          if (msg.triage) setTriageResult(msg.triage);
                          setReplySentOk(false);
                        }}
                        className="w-full text-left px-2.5 py-1.5 rounded border border-[#27272A] hover:border-[#D4AF37] text-xs flex items-center justify-between gap-2 transition"
                      >
                        <span className="truncate text-zinc-200">
                          <strong>{msg.from_name}</strong>: {msg.subject}
                        </span>
                        {msg.triage && (
                          <span className="shrink-0 px-1.5 py-0.5 rounded bg-[#10B981]/15 text-[#10B981] text-[10px]">
                            {msg.triage.category}
                          </span>
                        )}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              <div className="flex flex-wrap gap-2">
                {(
                  [
                    "Interested",
                    "Soft Objection",
                    "Referral",
                    "Out of Office",
                  ] as const
                ).map((label) => (
                  <button
                    key={label}
                    type="button"
                    disabled={triaging}
                    onClick={() => handleDemoReply(label)}
                    className="px-3 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] border border-[#27272A] text-zinc-200 hover:border-[#D4AF37] hover:text-[#D4AF37] transition disabled:opacity-50"
                  >
                    {label}
                  </button>
                ))}
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs text-zinc-400 mb-1">
                    Prospect Name
                  </label>
                  <input
                    type="text"
                    value={triageProspectName}
                    onChange={(e) => setTriageProspectName(e.target.value)}
                    className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm text-zinc-100 focus:outline-none focus:border-[#D4AF37]"
                  />
                </div>
                <div>
                  <label className="block text-xs text-zinc-400 mb-1">
                    Company Name
                  </label>
                  <input
                    type="text"
                    value={triageCompanyName}
                    onChange={(e) => setTriageCompanyName(e.target.value)}
                    className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm text-zinc-100 focus:outline-none focus:border-[#D4AF37]"
                  />
                </div>
              </div>

              <div>
                <label className="block text-xs text-zinc-400 mb-1">
                  Inbound Prospect Reply
                </label>
                <textarea
                  rows={5}
                  value={replyText}
                  onChange={(e) => setReplyText(e.target.value)}
                  className="w-full rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-sm text-zinc-100 focus:outline-none focus:border-[#D4AF37]"
                />
              </div>

              {triageError && (
                <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-300">
                  {triageError}
                </div>
              )}

              <button
                type="button"
                disabled={triaging}
                onClick={() => runTriage(replyText)}
                className="w-full inline-flex items-center justify-center gap-2 rounded-lg bg-[#D4AF37] text-[#09090B] font-semibold text-sm py-2.5 px-4 hover:bg-[#c5a030] transition disabled:opacity-60"
              >
                {triaging ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <Send className="w-4 h-4" />
                )}
                {triaging ? "Classifying Reply..." : "Triage & Draft Reply"}
              </button>
            </div>

            {/* Triage Output Panel */}
            <div className="bg-[#111114] border border-[#27272A] rounded-xl p-6 space-y-4">
              <h3 className="text-base font-semibold text-zinc-100">
                Copilot Decision &amp; Drafted Response
              </h3>

              {triageResult ? (
                <div className="space-y-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="px-3 py-1 rounded-full text-xs font-semibold bg-[#10B981]/15 text-[#10B981] border border-[#10B981]/30">
                      Intent: {triageResult.category} (
                      {Math.round(triageResult.confidence * 100)}%)
                    </span>
                    <span className="px-3 py-1 rounded-full text-xs font-medium bg-[#D4AF37]/15 text-[#D4AF37] border border-[#D4AF37]/30">
                      CRM Stage: {triageResult.crm_stage_update}
                    </span>
                  </div>

                  <div className="p-3 rounded-lg bg-[#09090B] border border-[#27272A] text-xs">
                    <div className="text-zinc-400 font-medium mb-1">
                      Recommended CRM Action
                    </div>
                    <p className="text-zinc-200 leading-relaxed">
                      {triageResult.recommended_action}
                    </p>
                  </div>

                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-medium text-zinc-400">
                        Ready-to-Send Reply
                      </span>
                      <button
                        type="button"
                        onClick={() =>
                          handleCopyText("triage", triageResult.drafted_reply)
                        }
                        className="inline-flex items-center gap-1 text-xs text-[#D4AF37] hover:underline"
                      >
                        <Copy className="w-3.5 h-3.5" />
                        {copiedKey === "triage" ? "Copied!" : "Copy Reply"}
                      </button>
                    </div>
                    <pre className="whitespace-pre-wrap font-sans text-sm text-zinc-100 p-4 rounded-lg bg-[#09090B] border border-[#27272A] leading-relaxed">
                      {triageResult.drafted_reply}
                    </pre>

                    <div className="flex flex-col sm:flex-row gap-2 pt-2">
                      <input
                        type="email"
                        value={replyToEmail}
                        onChange={(e) => setReplyToEmail(e.target.value)}
                        placeholder="Recipient email..."
                        className="flex-1 rounded-lg bg-[#09090B] border border-[#27272A] px-3 py-2 text-xs text-zinc-100 focus:outline-none focus:border-[#D4AF37]"
                      />
                      <button
                        type="button"
                        disabled={sendingReply || !replyToEmail.trim()}
                        onClick={handleSendDraftedReply}
                        className="inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-lg text-xs font-semibold bg-[#10B981] text-[#09090B] hover:bg-[#0ea572] transition disabled:opacity-50"
                      >
                        {sendingReply ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Send className="w-3.5 h-3.5" />
                        )}
                        {sendingReply ? "Sending..." : "Send Reply"}
                      </button>
                    </div>
                    {replySentOk && (
                      <div className="text-xs text-[#10B981] flex items-center gap-1.5 pt-1">
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        Reply sent via Hostinger SMTP to {replyToEmail}.
                      </div>
                    )}
                  </div>
                </div>
              ) : (
                <div className="p-8 rounded-lg bg-[#09090B] border border-[#27272A] text-center text-xs text-zinc-400">
                  Click one of the 4 demo buttons, sync your Hostinger inbox, or
                  submit an inbound reply.
                </div>
              )}
            </div>
          </div>
        )}
      </main>

      {/* Sent & DNC Ledger Modal */}
      {ledgerOpen && (
        <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="w-full max-w-4xl bg-[#111114] border border-[#27272A] rounded-xl shadow-2xl overflow-hidden flex flex-col max-h-[85vh]">
            <div className="px-5 py-4 border-b border-[#27272A] flex items-center justify-between gap-3">
              <div>
                <h2 className="text-base font-semibold text-zinc-100 flex items-center gap-2">
                  <Database className="w-4 h-4 text-[#10B981]" />
                  Sent &amp; DNC Ledger ({ledgerItems.length})
                </h2>
                <p className="text-xs text-zinc-400">
                  All companies marked SENT or DNC in sdr.db are automatically skipped on future missions.
                </p>
              </div>
              <div className="flex items-center gap-2">
                <a
                  href={`${API_BASE}/api/ledger/export-csv`}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] border border-[#D4AF37]/50 text-[#D4AF37] hover:bg-[#D4AF37]/10 transition"
                >
                  <Download className="w-3.5 h-3.5" />
                  Download Ledger CSV
                </a>
                <button
                  type="button"
                  onClick={() => setLedgerOpen(false)}
                  className="p-1.5 rounded-lg bg-[#09090B] border border-[#27272A] text-zinc-400 hover:text-zinc-100"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            </div>

            <div className="p-5 overflow-y-auto flex-1">
              {loadingLedger ? (
                <div className="flex items-center justify-center py-12 text-xs text-zinc-400 gap-2">
                  <Loader2 className="w-4 h-4 animate-spin" />
                  Loading ledger from sdr.db...
                </div>
              ) : ledgerItems.length === 0 ? (
                <div className="py-12 text-center text-xs text-zinc-400">
                  No SENT or DNC companies recorded yet.
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs border-collapse">
                    <thead>
                      <tr className="border-b border-[#27272A] text-zinc-400">
                        <th className="py-2 pr-3">Company</th>
                        <th className="py-2 pr-3">Domain</th>
                        <th className="py-2 pr-3">Contact</th>
                        <th className="py-2 pr-3">Email</th>
                        <th className="py-2 pr-3">Status</th>
                        <th className="py-2">Mission</th>
                      </tr>
                    </thead>
                    <tbody>
                      {ledgerItems.map((item) => (
                        <tr key={item.id} className="border-b border-[#27272A]/60 text-zinc-200">
                          <td className="py-2.5 pr-3 font-medium">{item.company_name}</td>
                          <td className="py-2.5 pr-3 font-mono text-zinc-400">{item.domain || "-"}</td>
                          <td className="py-2.5 pr-3">{item.contact_name || "-"}</td>
                          <td className="py-2.5 pr-3 font-mono">
                            {item.sent_to_email || item.verified_email || "-"}
                          </td>
                          <td className="py-2.5 pr-3">
                            <span
                              className={`px-2 py-0.5 rounded-full text-[10px] font-semibold border ${
                                item.status === "SENT"
                                  ? "bg-[#10B981]/15 text-[#10B981] border-[#10B981]/30"
                                  : "bg-red-500/15 text-red-300 border-red-500/30"
                              }`}
                            >
                              {item.status}
                            </span>
                          </td>
                          <td className="py-2.5 font-mono text-zinc-400">#{item.mission_id}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
