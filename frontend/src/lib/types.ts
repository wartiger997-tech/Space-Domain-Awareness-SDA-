export type RiskLevel = "green" | "amber" | "red";
export type SourceGroup = "active" | "starlink" | "debris" | "history" | "unknown";
export type Frame = "ECI" | "ECEF" | "GEODETIC";

export interface CatalogEntry {
  norad_id: number;
  name: string;
  source: SourceGroup;
  line1: string;
  line2: string;
  epoch: string;
  inclination_deg: number;
  raan_deg: number;
  eccentricity: number;
  arg_perigee_deg: number;
  mean_anomaly_deg: number;
  mean_motion_rev_day: number;
  bstar: number;
  semi_major_axis_km: number;
  apogee_km: number;
  perigee_km: number;
  period_minutes: number;
}

export interface CatalogSummary {
  total_objects: number;
  sources: Record<string, number>;
  fetched_at: string | null;
  index: Record<string, unknown>;
}

export interface PropagationResponse {
  start: string;
  end: string;
  step_seconds: number;
  frame: Frame;
  times: string[];
  objects: Array<{
    norad_id: number;
    name: string;
    source: SourceGroup;
    epoch: string;
  }>;
  samples: number[][][];
}

export interface Conjunction {
  conjunction_id: string;
  primary_norad_id: number;
  primary_name: string;
  secondary_norad_id: number;
  secondary_name: string;
  tca: string;
  miss_distance_km: number;
  relative_velocity_km_s: number;
  probability_of_collision: number;
  risk_level: RiskLevel;
  risk_score: number;
  primary_position_ecef_km: number[];
  secondary_position_ecef_km: number[];
  screening_window_hours: number;
  covariance_sigma_km: number;
  hard_body_radius_km: number;
  relative_position_ecef_km?: number[];
  relative_velocity_ecef_km_s?: number[];
  b_plane_components_km?: Record<string, number>;
}

export interface ConjunctionResponse {
  generated_at: string;
  request: Record<string, unknown>;
  count: number;
  conjunctions: Conjunction[];
}

export interface Anomaly {
  norad_id: number;
  name: string;
  severity: RiskLevel;
  score: number;
  detected_at: string;
  previous_epoch: string;
  current_epoch: string;
  delta_inclination_deg: number;
  delta_sma_km: number;
  delta_raan_deg: number;
  delta_mean_motion_percent: number;
  reasons: string[];
}

export interface AnomalyResponse {
  generated_at: string;
  compared_objects: number;
  anomalies: Anomaly[];
}

export interface DashboardSummary {
  generated_at: string;
  catalogue: {
    total: number;
    sources: Record<string, number>;
    fetched_at: string | null;
  };
  conjunctions: {
    count: number;
    by_risk: Record<RiskLevel, number>;
    next_tca: string | null;
    next_miss_km: number | null;
  };
  anomalies: {
    count: number;
    by_severity: Record<RiskLevel, number>;
  };
}