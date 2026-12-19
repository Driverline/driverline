export interface LoadedDataset {
  instrument_key: string;
  display_name: string;
  timeframe: string;
  version: string;
  source_type: string;
  source_label: string;
}

export interface AuthConfig {
  app_name: string;
  dev_auth: boolean;
  sso_enabled: boolean;
  datasets: LoadedDataset[];
}

export interface User {
  id: string;
  display_name: string;
  provider: string;
  roles: string[];
}

export interface InstrumentSpec {
  contract_size: number;
  tick_size: number;
  price_precision: number;
  volume_min: number;
  volume_step: number;
  volume_max: number;
  margin_rate: number;
  spread_price: number;
  execution_model: string;
}

export interface Instrument {
  id: string;
  key: string;
  deriv_symbol: string;
  display_name: string;
  market_class: string;
  quote_currency: string;
  spec_version: string;
  spec_source: string;
  identity_verified: boolean;
  tradable: boolean;
  spec: InstrumentSpec;
  disclaimer: string;
}

export interface Position {
  id: string;
  side: 'buy' | 'sell';
  volume: number;
  entry_price: number;
  stop_loss: number | null;
  take_profit: number | null;
  trailing_stop: number | null;
  status: string;
  opened_at: string;
  closed_at: string | null;
  realized_pnl: number;
  floating_pnl: number;
  ambiguous: boolean;
}

export interface Order {
  id: string;
  side: 'buy' | 'sell';
  order_type: string;
  volume: number;
  limit_price: number | null;
  stop_price: number | null;
  stop_loss: number | null;
  take_profit: number | null;
  trailing_stop: number | null;
  status: string;
  reject_reason: string | null;
  fill_price: number | null;
  created_at: string;
  filled_at: string | null;
  cancelled_at: string | null;
}

export interface Deal {
  id: string;
  deal_type: string;
  side: string;
  volume: number;
  price: number;
  commission: number;
  swap: number;
  realized_pnl: number;
  sim_time: string;
}

export interface RiskEvent {
  id: string;
  rule_type: string;
  enforcement: string;
  threshold: number | null;
  observed_value: number | null;
  action: string;
  detail: string;
  sim_time: string;
  created_at: string;
}

export interface ClockEvent {
  id: string;
  event_type: string;
  sim_time_before: string;
  sim_time_after: string;
  rate_before: number;
  rate_after: number;
  reason: string | null;
  server_time: string;
}

export interface SessionState {
  session: {
    id: string;
    name: string;
    status: 'running' | 'paused' | 'finished';
    control_mode: string;
    assignment_attempt_id?: string | null;
    rate: number;
    sim_time: string;
    start_time: string;
    end_time: string;
    server_time: string;
    instrument: {
      id: string;
      key: string;
      deriv_symbol: string;
      display_name: string;
      market_class: string;
      price_precision: number;
      volume_min: number;
      volume_step: number;
      volume_max: number;
      contract_size: number;
      margin_rate: number;
      spec_version: string;
      spec_source: string;
    };
    dataset: {
      id: string;
      timeframe: string;
      version: string;
      source_type: string;
      source_label: string;
      checksum: string;
      row_count: number;
      start_time: string;
      end_time: string;
    };
    visible_bars: number;
    position_count: number;
    pending_order_count: number;
  };
  account: {
    currency: string;
    initial_balance: number;
    balance: number;
    equity: number;
    floating_pnl: number;
    used_margin: number;
    free_margin: number;
    margin_level: number | null;
    drawdown: number;
    drawdown_pct: number;
    daily_pnl: number;
    high_water_mark: number;
  };
  quote: { mid: number; bid: number; ask: number; spread: number };
  positions: Position[];
  pending_orders: Order[];
  orders: Order[];
  deals: Deal[];
  risk_events: RiskEvent[];
  clock_events: ClockEvent[];
  roles: string[];
}

export interface Candle {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
}

export interface CandleResponse {
  session_id: string;
  sim_time: string;
  visible_until: string;
  timeframe: string;
  base_timeframe: string;
  candles: Candle[];
}

export interface SessionSummary {
  id: string;
  name: string;
  status: 'running' | 'paused' | 'finished';
  rate: number;
  sim_time: string;
  instrument: string;
  instrument_key: string;
  equity: number | null;
  created_at: string;
}

export interface AdminDataset {
  id: string;
  instrument_key: string;
  display_name: string;
  timeframe: string;
  version: string;
  source_type: string;
  source_label: string;
  checksum: string;
  row_count: number;
  validation_state: string;
  start_time: string;
  end_time: string;
  created_at: string;
  is_latest: boolean;
}

export interface AdminDatasetImport {
  instrument_key: string;
  timeframe: string;
  version: string;
  source_type: string;
  source_label: string;
  csv_text: string;
  checksum: string | null;
}

export interface ClassSummary {
  id: string;
  name: string;
  description?: string | null;
  instructor_user_id?: string;
  created_at?: string;
  assignment_count?: number;
  member_count?: number;
}

export interface ClassMember {
  user_id: string;
  display_name?: string | null;
  role: string;
  status: string;
  joined_at?: string | null;
}

export interface ClassDetail {
  class: ClassSummary;
  members: ClassMember[];
}

export interface AssignmentSummary {
  id: string;
  title: string;
  description?: string | null;
  status: string;
  is_template: boolean;
  due_at?: string | null;
  created_at: string;
  published_at?: string | null;
}

export interface AssignmentDetail {
  assignment: {
    id: string;
    class_id?: string | null;
    title: string;
    description?: string | null;
    status: string;
    is_template: boolean;
    rules: Record<string, unknown>;
    constraints: Record<string, unknown>;
    simulation_settings: Record<string, unknown>;
    grading_policy: Record<string, unknown>;
    due_at?: string | null;
    instrument_key?: string | null;
    dataset_version?: string | null;
    dataset_id?: string | null;
  };
  attempt: {
    id: string;
    status: string;
    session_id?: string | null;
    automated_score?: number | null;
    manual_score?: number | null;
    final_score?: number | null;
    submitted_at?: string | null;
  } | null;
}

export interface SubmissionSummary {
  attempt_id: string;
  student_user_id: string;
  display_name?: string | null;
  status: string;
  started_at?: string | null;
  submitted_at?: string | null;
  automated_score?: number | null;
  manual_score?: number | null;
  final_score?: number | null;
  feedback?: string | null;
}

export interface AssignmentReport {
  assignment_id: string;
  title: string;
  status: string;
  participants: number;
  submitted: number;
  graded: number;
  average_score?: number | null;
  min_score?: number | null;
  max_score?: number | null;
}

export interface JournalEntry {
  id: string;
  entry_type: string;
  content: string;
  created_at: string;
}

export interface InstructorDashboard {
  classes: { id: string; name: string; assignment_count: number; member_count: number }[];
}

export interface StudentDashboard {
  classes: { id: string; name: string }[];
  assignments: {
    id: string;
    title: string;
    status: string;
    due_at?: string | null;
    attempt_status: string;
    final_score?: number | null;
  }[];
}
