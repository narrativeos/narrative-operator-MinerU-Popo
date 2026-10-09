import { useState } from "react";
import type { SourceMode } from "./UploadZone";

interface Props {
  models: string[];
  files: File[];
  /** 数据源模式「输出文件夹」：已选择的 MinerU 成果文件夹路径。 */
  folder: string | null;
  sourceMode: SourceMode;
  disabled: boolean;
  onSubmit: (model: string) => void;
}

const MODEL_LABELS: Record<string, string> = {
  mineru: "MinerU",
  monkeyocr: "MonkeyOCR",
  "PaddleOCR-VL-1.5": "PaddleOCR-VL-1.5",
  dolphin: "Dolphin",
  "glm-ocr": "GLM-OCR",
};

export default function TaskForm({ models, files, folder, sourceMode, disabled, onSubmit }: Props) {
  const [model, setModel] = useState("mineru");
  const [submitting, setSubmitting] = useState(false);

  const hasSource = sourceMode === "folder" ? !!folder : files.length > 0;
  const sourceLabel = sourceMode === "folder" ? (folder ? "1 个文件夹" : "0 个文件夹") : `${files.length} 个文件`;

  return (
    <div className="parse-form">
      <div className="field">
        <label>OCR 来源模型</label>
        <select value={model} onChange={(e) => setModel(e.target.value)} disabled={disabled}>
          {(models.length > 0 ? models : ["mineru"]).map((m) => (
            <option key={m} value={m}>
              {MODEL_LABELS[m] ?? m}
            </option>
          ))}
        </select>
        <small>
          {sourceMode === "folder"
            ? "文件夹内 OCR 输出所属的解析系统，决定归一化方式。"
            : "ZIP 内 OCR 输出所属的解析系统，决定归一化方式。"}
        </small>
      </div>

      <button
        className="btn primary"
        disabled={disabled || !hasSource || submitting}
        onClick={async () => {
          setSubmitting(true);
          try {
            onSubmit(model);
          } finally {
            setSubmitting(false);
          }
        }}
      >
        {submitting ? "提交中..." : `开始处理（${sourceLabel}）`}
      </button>
    </div>
  );
}
