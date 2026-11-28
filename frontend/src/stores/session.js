export const state = {session: JSON.parse(sessionStorage.getItem('demo-session') || 'null'), spec:null,
                      cases:[], runs:[], evidence:[], audit:[], draft:null, shifts:[], currentShiftId:null,
                      heldSeal:null, sealCheck:null};

export function setSession(session) {
  state.session = session;
  state.spec = null;
  state.draft = null;
  state.heldSeal = null;
  state.sealCheck = null;
  if (session) sessionStorage.setItem('demo-session', JSON.stringify(session));
  else sessionStorage.removeItem('demo-session');
}
