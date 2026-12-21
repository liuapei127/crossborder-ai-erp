import { useEffect, useRef, useState } from 'react';
import { apiFetch, type BriefIssue, type BriefSchedule, type ExecutiveBrief } from '@/lib/api';
import { useAgentStream } from '@/components/ai/AgentStream';

const initial = {store:'',sku:'',days:7,end:''};
export function useBrief() {
  const stream = useAgentStream();
  const [reports,setReports] = useState<ExecutiveBrief[]>([]);
  const [schedule,setSchedule] = useState<BriefSchedule>();
  const [scheduleError,setScheduleError] = useState(false);
  const [selected,setSelected] = useState<string|null>(null);
  const [filters,setFilters] = useState(initial);
  const [busy,setBusy] = useState(true);
  const [message,setMessage] = useState('');
  const request = useRef<AbortController|null>(null);
  const daily = reports.find(r=>r.id===schedule?.report_id);
  const report = selected===null ? daily ?? reports[0] : reports.find(r=>r.id===selected);

  function cancel() {
    request.current?.abort();
    setBusy(false);
    setMessage('');
  }
  function change(patch:Partial<typeof filters>) {
    cancel();
    setFilters({...filters,...patch});
    setSelected('');
  }
  function show(r?:ExecutiveBrief) {
    cancel();
    setSelected(r?.id ?? '');
    setFilters(r ? {sku:r.filters.sku_code||'',store:r.filters.store_id||'',days:r.days,end:r.filters.as_of||''} : initial);
  }
  async function load(action:'history'|'generate'|'confirm', issue?:BriefIssue) {
    cancel();
    const controller = new AbortController();
    request.current = controller;
    const signal = controller.signal;
    setBusy(true);
    try {
      if(action==='confirm' && issue && report) {
        await apiFetch('/api/ai/briefs/'+report.id+'/'+issue.id+'/confirm',{method:'POST',signal});
        if(!signal.aborted) setMessage('已创建整改单，刷新晨报可查看进度');
      } else if(action==='generate') {
        const response = await stream.run('morning_brief',{
          store_id:filters.store.trim()||undefined, sku_code:filters.sku.trim()||undefined,
          sales_window_days:filters.days,extra:{as_of:filters.end||undefined}
        }, signal);
        const r = response.executive_brief;
        if(!r) throw Error('未取得晨报');
        if(!signal.aborted) {
          setReports(old=>[r,...old.filter(x=>x.id!==r.id)]);
          setSelected(r.id);
        }
      } else {
        const history = await apiFetch<ExecutiveBrief[]>('/api/ai/briefs',{signal});
        if(!signal.aborted) {
          setReports(history);
          setSelected(null);
          setFilters(initial);
        }
      }
    } catch(e) {
      if(!signal.aborted) setMessage(e instanceof Error?e.message:'晨报加载失败');
    } finally {
      if(!signal.aborted) setBusy(false);
    }
  }
  useEffect(()=>{
    const controller = new AbortController();
    const {signal} = controller;
    let timer:number;
    let lastId:string|null|undefined;
    let first = true;
    // Refresh the daily edition without discarding an open archive or filter form.
    async function sync() {
      let delay = 60000;
      try {
        const state = await apiFetch<BriefSchedule>('/api/ai/briefs/schedule',{signal}).catch(()=>undefined);
        if(signal.aborted) return;
        setSchedule(state);
        setScheduleError(!state);
        if(state?.state==='pending' || state?.state==='running') delay = 8000;
        if(first || (state?.report_id && lastId!==state.report_id)) {
          const history = await apiFetch<ExecutiveBrief[]>('/api/ai/briefs',{signal});
          if(signal.aborted) return;
          setReports(old=>[...history,...old.filter(x=>!history.some(r=>r.id===x.id))]);
        }
        lastId = state?.report_id;
      } catch(e) {
        if(!signal.aborted) setMessage(e instanceof Error ? e.message : '晨报加载失败');
      } finally {
        if(!signal.aborted) {
          if(first && !request.current) setBusy(false);
          first = false;
          timer = window.setTimeout(sync,delay);
        }
      }
    }
    void sync();
    return ()=>{controller.abort(); request.current?.abort(); window.clearTimeout(timer)};
  },[]);
  return {reports,report,schedule,scheduleError,daily,filters,busy,message,change,show,load,preview:stream.preview};
}
