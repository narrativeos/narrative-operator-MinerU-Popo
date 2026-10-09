import type { TaskEntry } from "../App";

interface Props {
  tasks: TaskEntry[];
  selectedTaskId: string | null;
  onSelect: (taskId: string) => void;
}

const STATUS_LABEL: Record<string, string> = {
  pending: "排队中",
  processing: "处理中",
  completed: "已完成",
  failed: "失败",
};

export default function TaskList({ tasks, selectedTaskId, onSelect }: Props) {
  if (tasks.length === 0) {
    return <div className="joblist-empty">暂无任务 — 拖入 OCR 输出 ZIP 开始处理</div>;
  }
  return (
    <div className="joblist">
      {tasks.map((task) => (
        <div
          key={task.taskId}
          className={`job ${task.taskId === selectedTaskId ? "selected" : ""}`}
          onClick={() => onSelect(task.taskId)}
        >
          <div className="job-head">
            <span className="job-name" title={task.name}>
              {task.name}
            </span>
            <span className={`job-status ${task.status}`}>{STATUS_LABEL[task.status] ?? task.status}</span>
          </div>
          {(task.status === "processing" || task.status === "pending") && (
            <div className="progress indeterminate">
              <div className="progress-bar" />
            </div>
          )}
          <div className="job-meta">
            <span>{task.model}</span>
            {task.progress && <span>{task.progress}</span>}
            <span>{new Date(task.createdAt).toLocaleTimeString()}</span>
          </div>
          {task.error && <div className="job-error">{task.error}</div>}
        </div>
      ))}
    </div>
  );
}
