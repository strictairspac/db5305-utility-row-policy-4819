/** @typedef {{id:number, title:string, payload:object, author:string}} BusinessCase */
/** @typedef {{id:number, case_id:number, status:'queued'|'running'|'complete'|'failed'}} Run */
/** @typedef {{id:number, run_id:number, digest:string, report:{summary:string, metrics:object, sections:Array}, shift_id?:number}} Evidence */
/** @typedef {{shift_id:number, status:'未封存'|'核对通过'|'核对不符', code:'unsealed'|'verified'|'mismatch', differences:Array, messages:Array}} SealCheck */
