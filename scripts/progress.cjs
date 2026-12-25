// Only complete, explicitly marked lines in public assistant text are reports.
function progress(emit){
  const seen=new Set()
  let pending=''
  function line(s){
    if(!s.startsWith('@@DSH_PROGRESS '))return s
    const message=s.slice(15).replace(/[\x00-\x1f\x7f]/g,' ').trim().slice(0,140)
    if(message&&!seen.has(message)&&seen.size<12){
      seen.add(message)
      emit({report:message})
    }
    return ''
  }
  return {
    push(text){
      pending+=text
      const lines=pending.split('\n')
      pending=lines.pop()
      for(const s of lines)line(s)
    },
    finish(text){
      return text.replace(/^@@DSH_PROGRESS [^\n]*\n?/gm,line)
    }
  }
}
module.exports=progress
