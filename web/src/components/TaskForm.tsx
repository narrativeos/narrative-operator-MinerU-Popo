import { useState } from "react";

interface Props {
  models: string[];
  files: File[];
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

export default function TaskForm({ models, files, disabled, onSubmit }: Props) {
  const [model, setModel] = useState("mineru");
  const [submitting, setSubmitting] = useState(false);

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
        <small>ZIP 内 OCR 输出所属的解析系统，决定归一化方式。</small>
      </div>

      <button
        className="btn primary"
        disabled={disabled || files.length === 0 || submitting}
        onClick={async () => {
          setSubmitting(true);
          try {
            onSubmit(model);
          } finally {
            setSubmitting(false);
          }
        }}
      >
        {submitting ? "提交中..." : `开始处理（${files.length} 个文件）`}
      </button>
    </div>
  );
}
