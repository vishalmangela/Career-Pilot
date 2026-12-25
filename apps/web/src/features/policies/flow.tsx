"use client";

import "@xyflow/react/dist/style.css";
import { Background, Controls, Handle, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { useMemo } from "react";
import { cn } from "@/lib/utils";
import type { FlowEdge, FlowNode } from "./model";

type Data = { node: FlowNode; selected: boolean; onSelect?: (id: string) => void };

const KIND_VAR: Record<FlowNode["kind"], string> = {
  trigger: "var(--airway)",
  search: "var(--airway)",
  branch: "var(--caution)",
  action: "var(--terrain)",
  approval: "var(--clearance)",
  external: "var(--clearance)",
};
const KIND_TEXT: Record<FlowNode["kind"], string> = { trigger: "Trigger", search: "Search", branch: "Condition", action: "Preparation", approval: "Approval", external: "External action" };

function PolicyNode({ data }: NodeProps<Node<Data>>) {
  const { node, selected, onSelect } = data;
  const body = (
    <>
      <span className="block text-xs text-ink-2">{KIND_TEXT[node.kind]}</span>
      <span className="block font-semibold break-words">{node.title}</span>
      {node.lines.map((l, i) => (
        <span key={i} className="block text-xs break-words text-ink-2">
          {l}
        </span>
      ))}
    </>
  );
  const cls = cn("block w-64 rounded-sm border bg-surface py-2 pr-3 pl-4 text-left text-sm", selected ? "border-airway ring-2 ring-airway" : "border-rule");
  const style = { boxShadow: `inset 6px 0 0 ${KIND_VAR[node.kind]}` };
  return (
    <>
      {node.kind !== "trigger" ? <Handle type="target" position={Position.Top} isConnectable={false} /> : null}
      {onSelect ? (
        <button type="button" className={cn(cls, "nodrag cursor-pointer")} style={style} onClick={() => onSelect(node.id)} aria-pressed={selected} data-testid={`flow-node-${node.id}`}>
          {body}
        </button>
      ) : (
        <div className={cls} style={style} data-testid={`flow-node-${node.id}`}>
          {body}
        </div>
      )}
      <Handle type="source" position={Position.Bottom} isConnectable={false} />
    </>
  );
}

const nodeTypes = { policy: PolicyNode };

/** The policy as a graph. With onSelect, each step is a button that opens its form in the editor. */
export function FlowCanvas({ nodes, edges, selected, onSelect, label }: { nodes: FlowNode[]; edges: FlowEdge[]; selected?: string | null; onSelect?: (id: string) => void; label: string }) {
  const rfNodes = useMemo<Node<Data>[]>(
    () => nodes.map((n) => ({ id: n.id, type: "policy", position: { x: n.x, y: n.y }, data: { node: n, selected: selected === n.id, onSelect }, draggable: false, selectable: false, focusable: false })),
    [nodes, selected, onSelect],
  );
  const rfEdges = useMemo<Edge[]>(() => edges.map((e) => ({ id: e.id, source: e.source, target: e.target, label: e.label || undefined, type: "smoothstep", focusable: false })), [edges]);
  const height = Math.min(680, Math.max(340, Math.max(...nodes.map((n) => n.y), 0) + 170));
  return (
    <div className="rounded-md border border-rule bg-sunken" style={{ height }} role="group" aria-label={label} data-testid="policy-flow">
      <ReactFlow
        nodes={rfNodes}
        edges={rfEdges}
        nodeTypes={nodeTypes}
        fitView
        fitViewOptions={{ padding: 0.12, maxZoom: 1 }}
        minZoom={0.3}
        maxZoom={1.5}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        nodesFocusable={false}
        edgesFocusable={false}
        zoomOnScroll={false}
        preventScrolling={false}
      >
        <Background gap={24} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
