export type AdminIdentity = { tenant_id: string; principal_id: string; role: 'tenant_admin' };
export type TenantSettings = { tenant_id: string; display_name: string; kind: string; business_enabled: boolean; orders_enabled: boolean; refunds_enabled: boolean };
export type MobileCall = { session_id: string; principal_id: string; mode: string; state: string; activity: string; started_at: string; ended_at: string | null };
export type TelephonyCall = { call_id: string; principal_id: string; destination: string; codec: string; provider_mode: string; status: string; created_at: string; updated_at: string; ended_at: string | null };
export type Recording = { call_id: string; consented_by: string; consented_at: string; expires_at: string; state: string; playable: boolean; within_retention: boolean; duration_seconds: number; recorded_at: string | null };
export type OperationPolicy = { enabled: boolean; call_daily_limit: number; message_daily_limit: number; calls_today: number; messages_today: number };
export type DashboardData = {
  settings: TenantSettings;
  operations: OperationPolicy;
  calls: { active: TelephonyCall[]; recent: TelephonyCall[]; active_count: number; recent_count: number };
  voice: { active: MobileCall[]; recent: MobileCall[]; active_count: number } | null;
  recordings: { items: Recording[]; total: number; playable: number };
};

export type InvestigationEvent =
  | { kind: 'started' }
  | { kind: 'tool_started'; name: string }
  | { kind: 'tool_finished'; name: string; ok: boolean }
  | { kind: 'result'; status: string; reason: string | null; reply: string; record: Record<string, string>;
      citations: { citation_id: string; source: string; excerpt: string }[] }
  | { kind: 'error' };

export type InvestigationMessage = import('ai').UIMessage<unknown, { investigation: InvestigationEvent }>;

export type Byok = { provider: string; credential: string; monthly_cap_usd: number | string; session_cap_usd: number | string;
  updated_at: string; mode: 'request_only'; approval_required: true };

export type Quote = { quote_id: string; channel: 'pstn' | 'whatsapp'; destination: string; max_seconds: number;
  estimate_usd: number | string; fingerprint: string; expires_at: string; decision: 'pending' | 'approved' | 'rejected' };

export type SpendingReport = {
  tenant_id: string; external_spend_usd: number; enforced_external_budget_usd: number; paid_dispatch_enabled: false;
  local_usage: { capability: string; provider: string; operation: string; reserved: number; succeeded: number; failed: number;
    cancelled: number; pending: number }[];
  calls_today: number; messages_today: number;
  quotes: { pending: number; approved: number; rejected: number };
  byok: Byok | null; vault_ready: boolean;
};
