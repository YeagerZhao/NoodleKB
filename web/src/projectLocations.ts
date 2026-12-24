// Presentation only. The API resolves and validates the selected physical directory.
export function pastedFolder(input:string){
  // Windows Explorer's “Copy as path” wraps paths in quotes.
  return input.replace(/^\s*"(.+)"\s*$/,'$1')
}

export function folderPath(parent:string,...parts:string[]){
  const windows=/^[a-z]:[\\/]/i.test(parent)
  const base=windows ? parent.replaceAll('/','\\') : parent
  return [base.replace(/[\\/]+$/,''), ...parts].join(windows?'\\':'/')
}

export function projectLocation(project:{path?:string;prefix:string},path:string){
  if(!project.path)return path
  if(path===project.prefix)return project.path
  if(!path.startsWith(project.prefix+'/'))return path
  return folderPath(project.path,...path.slice(project.prefix.length+1).split('/'))
}
