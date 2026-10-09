/**
 * Tauri 运行时检测与 Rust 命令的类型化封装。
 * 浏览器环境下 isTauri() 为 false，所有命令不可用（调用方需降级）。
 */

import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

export function isTauri(): boolean {
  return "__TAURI_INTERNALS__" in window;
}

export type SetupPhase = "idle" | "running" | "ready" | "failed";

export interface SetupState {
  phase: SetupPhase;
  step: string;
  detail: string;
  error: string | null;
  model_path: string | null;
}

export interface SetupProgressEvent {
  step: string;
  detail: string;
  done: boolean;
  error: string | null;
}

export interface PlatformInfo {
  os: "windows" | "macos" | "linux" | "other";
  arch: string;
  has_nvidia: boolean;
  backend: "cuda" | "mps" | "cpu";
}

export type ConnectionMode = "managed" | "external";

export interface ConnectionConfig {
  mode: ConnectionMode;
  external_url: string | null;
}

export interface ServiceStatus {
  running: boolean;
  healthy: boolean;
  api_port: number | null;
  engine: string;
  version: string | null;
}

export const setupStatus = (): Promise<SetupState> => invoke<SetupState>("setup_status");
export const platformInfo = (): Promise<PlatformInfo> => invoke<PlatformInfo>("platform_info");
export const runSetup = (): Promise<void> => invoke<void>("run_setup");
export const pickModelDir = (): Promise<string | null> => invoke<string | null>("pick_model_dir");
export const detectModel = (): Promise<string> => invoke<string>("detect_model");
export const startModelDownload = (): Promise<void> => invoke<void>("start_model_download");
export const getConnection = (): Promise<ConnectionConfig> => invoke<ConnectionConfig>("get_connection");
export const setConnection = (mode: ConnectionMode, externalUrl: string | null): Promise<ConnectionConfig> =>
  invoke<ConnectionConfig>("set_connection", { mode, externalUrl });
export const serviceStatus = (): Promise<ServiceStatus> => invoke<ServiceStatus>("service_status");
export const serviceLogs = (): Promise<string[]> => invoke<string[]>("service_logs");
export const startServices = (): Promise<ServiceStatus> => invoke<ServiceStatus>("start_services");
export const stopServices = (): Promise<void> => invoke<void>("stop_services");
export const pickFiles = (): Promise<string[]> => invoke<string[]>("pick_files");
export const pickFolder = (): Promise<string | null> => invoke<string | null>("pick_folder");
export const saveArtifact = (filename: string, bytes: Uint8Array): Promise<string> =>
  invoke<string>("save_artifact", { filename, bytes: Array.from(bytes) });
export const openPath = (path: string): Promise<void> => invoke<void>("open_path", { path });

export const onSetupProgress = (cb: (event: SetupProgressEvent) => void): Promise<UnlistenFn> =>
  listen<SetupProgressEvent>("setup-progress", (event) => cb(event.payload));
