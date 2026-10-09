import { useCallback, useRef, useState } from "react";
import { isTauri, pickFolder } from "../lib/tauri";

export type SourceMode = "zip" | "folder";

interface Props {
  /** 当前数据源模式。 */
  mode: SourceMode;
  onModeChange: (mode: SourceMode) => void;
  /** ZIP 模式：待上传文件列表。 */
  files: File[];
  onChange: (files: File[]) => void;
  /** 文件夹模式：已选择的 MinerU 成果文件夹绝对路径。 */
  folder: string | null;
  onFolderChange: (folder: string | null) => void;
  disabled: boolean;
}

function isZip(name: string): boolean {
  return name.toLowerCase().endsWith(".zip");
}

export default function UploadZone({ mode, onModeChange, files, onChange, folder, onFolderChange, disabled }: Props) {
  const desktop = isTauri();
  const [dragging, setDragging] = useState(false);
  const depth = useRef(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const [picking, setPicking] = useState(false);

  const addFiles = useCallback(
    (incoming: File[]) => {
      const valid = incoming.filter((f) => f && isZip(f.name));
      if (valid.length === 0) return;
      // 按文件名去重
      const merged = new Map(files.map((f) => [f.name, f]));
      for (const f of valid) merged.set(f.name, f);
      onChange(Array.from(merged.values()));
    },
    [files, onChange],
  );

  const pick = useCallback(async () => {
    setPicking(true);
    try {
      const path = await pickFolder();
      if (path) onFolderChange(path);
    } finally {
      setPicking(false);
    }
  }, [onFolderChange]);

  return (
    <div className="dropzone-wrap">
      <div className="source-modes" role="tablist" aria-label="数据源模式">
        <button
          type="button"
          role="tab"
          aria-selected={mode === "zip"}
          className={`source-mode-btn ${mode === "zip" ? "active" : ""}`}
          disabled={disabled}
          onClick={() => onModeChange("zip")}
        >
          ZIP 文件
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === "folder"}
          className={`source-mode-btn ${mode === "folder" ? "active" : ""}`}
          disabled={disabled || !desktop}
          title={desktop ? "" : "「输出文件夹」模式仅桌面版可用（需要本机文件夹路径）"}
          onClick={() => onModeChange("folder")}
        >
          输出文件夹
        </button>
      </div>

      {mode === "zip" ? (
        <div
          className={`dropzone ${dragging ? "dragging" : ""} ${disabled ? "disabled" : ""}`}
          onDragEnter={(e) => {
            e.preventDefault();
            depth.current += 1;
            setDragging(true);
          }}
          onDragLeave={(e) => {
            e.preventDefault();
            depth.current = Math.max(0, depth.current - 1);
            if (depth.current === 0) setDragging(false);
          }}
          onDragOver={(e) => e.preventDefault()}
          onDrop={(e) => {
            e.preventDefault();
            depth.current = 0;
            setDragging(false);
            if (disabled) return;
            addFiles(Array.from(e.dataTransfer.files));
          }}
        >
          <div className="dropzone-icon">⬆</div>
          <p>拖入 OCR 输出 ZIP（如 MinerU 的 middle_json 包），或</p>
          <button className="btn" disabled={disabled} onClick={() => inputRef.current?.click()}>
            选择文件
          </button>
          <input
            ref={inputRef}
            type="file"
            accept=".zip"
            multiple
            hidden
            onChange={(e) => {
              addFiles(Array.from(e.target.files ?? []));
              e.target.value = "";
            }}
          />
          {files.length > 0 && (
            <ul className="file-list">
              {files.map((f) => (
                <li key={f.name}>
                  <span className="file-name" title={f.name}>
                    {f.name}
                  </span>
                  <span className="file-size">{(f.size / 1024).toFixed(0)} KB</span>
                  <button className="file-remove" onClick={() => onChange(files.filter((x) => x !== f))} aria-label="remove">
                    ×
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : (
        <div className={`dropzone ${disabled ? "disabled" : ""}`}>
          <div className="dropzone-icon">📁</div>
          <p>选择 MinerU 成果文件夹（含 middle_json.json），提交后直接读取，无需打包上传</p>
          <button
            className="btn"
            disabled={disabled || !desktop || picking}
            onClick={() => void pick()}
          >
            {picking ? "选择中..." : "选择文件夹"}
          </button>
          {!desktop && <small>「输出文件夹」模式仅桌面版可用；浏览器请使用 ZIP 上传</small>}
          {folder && (
            <ul className="file-list">
              <li>
                <span className="file-name" title={folder}>
                  {folder}
                </span>
                <button className="file-remove" onClick={() => onFolderChange(null)} aria-label="remove">
                  ×
                </button>
              </li>
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
