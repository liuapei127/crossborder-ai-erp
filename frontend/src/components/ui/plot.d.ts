export interface PlotSpec {
  kind: "group" | "stack" | "bar" | "trend" | "bridge" | "doc" | "cash";
  rows: { name:string; v:(number|null)[]; color?:number; hint?:string }[];
  labels:string[];
  palette?:number[];
  unit?:string;
  right?:"%"|"单";
  bars?:boolean;
  tacos?:boolean;
}
export function renderPlot(spec:PlotSpec, width:number, uid:string):string;
