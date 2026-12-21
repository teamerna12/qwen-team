const fs=require('node:fs')
const path='private/activity.jsonl'
const events=fs.existsSync(path)?fs.readFileSync(path,'utf8').trim().split('\n').flatMap(line=>{try{return [JSON.parse(line)]}catch{return []}}).slice(-500):[]
function record(j,event){
 const row={time:Date.now(),job:j.id.slice(0,8),step:j.history.length+(j.action?1:0),action:j.action?.action||'-',event}
 if(fs.existsSync(path)&&fs.statSync(path).size>1024*1024)fs.renameSync(path,path+'.1')
 fs.appendFileSync(path,JSON.stringify(row)+'\n')
 events.push(row)
 if(events.length>500)events.shift()
}
module.exports={events,record}
