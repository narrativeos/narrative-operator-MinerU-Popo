import { useState } from "react";
import type { SubmitOptions } from "../api/popo";
import type { SourceMode } from "./UploadZone";

interface Props {
  models: string[];
  files: File[];
  /** 数据源模式「输出文件夹」：已选择的 MinerU 成果文件夹路径。 */
  folder: string | null;
  sourceMode: SourceMode;
  disabled: boolean;
  onSubmit: (model: string, options: SubmitOptions) => void;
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
  const [embedImages, setEmbedImages] = useState(false);
  const [outputEpub, setOutputEpub] = useState(false);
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

      <div className="field">
        <label>成果选项</label>
        <label className="check">
          <input
            type="checkbox"
            checked={embedImages}
            onChange={(e) => setEmbedImages(e.target.checked)}
            disabled={disabled}
          />
          图片内档化
        </label>
        <small>把成果引用的图片归档进成果目录，成果自我完整（否则仅引用 MinerU 文件夹）。</small>
        <label className="check">
          <input
            type="checkbox"
            checked={outputEpub}
            onChange={(e) => setOutputEpub(e.target.checked)}
            disabled={disabled}
          />
          输出 EPUB
        </label>
        <small>额外渲染 {`{doc_id}`} 的 EPUB 电子书并随 ZIP 成果输出。</small>
      </div>

      <button
        className="btn primary"
        disabled={disabled || !hasSource || submitting}
        onClick={async () => {
          setSubmitting(true);
          try {
            onSubmit(model, { embedImages, outputEpub });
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
