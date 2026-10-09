import { useCallback, useRef, useState } from "react";

interface Props {
  files: File[];
  onChange: (files: File[]) => void;
  disabled: boolean;
}

function isZip(name: string): boolean {
  return name.toLowerCase().endsWith(".zip");
}

export default function UploadZone({ files, onChange, disabled }: Props) {
  const [dragging, setDragging] = useState(false);
  const depth = useRef(0);
  const inputRef = useRef<HTMLInputElement>(null);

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

  return (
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
  );
}
