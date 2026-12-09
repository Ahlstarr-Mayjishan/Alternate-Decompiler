"""Validate an exported local place in real Studio command-bar context, without Play."""
import argparse, collections, json, subprocess, time, uuid
import xml.etree.ElementTree as ET
from pathlib import Path

TARGETS={'Script','LocalScript','ModuleScript','RemoteEvent','RemoteFunction','UnreliableRemoteEvent'}

def expected_inventory(place):
    wanted=[]
    def walk(item,parent):
        properties=item.find('Properties')
        values={p.attrib.get('name'):p.text or '' for p in properties}
        identity=parent+[[values.get('Name',item.attrib['class']),item.attrib['class']]]
        if item.attrib['class'] in TARGETS:
            wanted.append({'identity':identity,'source':values.get('Source'),'disabled':values.get('Disabled'),'runContext':values.get('RunContext')})
        for child in item.findall('Item'):walk(child,identity)
    for root in ET.parse(place).getroot().findall('Item'):walk(root,[])
    return wanted

def main():
    p=argparse.ArgumentParser();p.add_argument('--studio',required=True);p.add_argument('--place',type=Path,required=True);p.add_argument('--report',type=Path,required=True)
    p.add_argument('--manifest',type=Path)
    args=p.parse_args();args.report=args.report.resolve();args.place=args.place.resolve()
    if args.report.exists():raise RuntimeError('Choose a fresh report path')
    run=args.report.parent/('studio-'+uuid.uuid4().hex[:10]);run.mkdir(parents=True)
    wanted=expected_inventory(args.place);archives=[]
    if args.manifest:
        nodes=json.loads(args.manifest.read_text(encoding='utf-8'))['nodes'];index={n['id']:n for n in nodes}
        def identity(node):
            return (identity(index[node['parentId']]) if node.get('parentId') else [])+[[node['name'],node.get('studioClassName',node['className'])]]
        archives=[dict(identity=identity(n),originalClass=n['className']) for n in nodes if n.get('studioClassName')]
    encoded=json.dumps(dict(nodes=wanted,archives=archives),ensure_ascii=True)
    delimiter='='
    while ']'+delimiter+']' in encoded:delimiter+='='
    script='''assert(not game:GetService("RunService"):IsRunning(), "QA must run in edit context")
local Http=game:GetService("HttpService")
local packet=Http:JSONDecode(['''+delimiter+'['+encoded+']'+delimiter+'''])
local expected=packet.nodes
local expectedKeys={};for _,node in ipairs(expected) do expectedKeys[Http:JSONEncode(node.identity)]=true end
local target={Script=true,LocalScript=true,ModuleScript=true,RemoteEvent=true,RemoteFunction=true,UnreliableRemoteEvent=true}
local actual={};local classes={};local sourceCount=0;local editorAddedSettings=0
local function identity(object)
 local chain={}
 while object and object~=game do
  table.insert(chain,1,{object.Name,object.ClassName});object=object.Parent
 end
 return Http:JSONEncode(chain)
end
for _,object in ipairs(game:GetDescendants()) do
 if target[object.ClassName] then
  local key=identity(object)
  -- The installed Luau LSP plugin can add its settings module during startup.
  -- It is outside the input place; never exempt an expected exported identity.
  if not expectedKeys[key] and object.ClassName=="ModuleScript" and object.Name=="LuauLSP_Settings" and object.Parent and object.Parent.ClassName=="TestService" and object.Parent.Parent==game then
   editorAddedSettings+=1
  else
   classes[object.ClassName]=(classes[object.ClassName] or 0)+1
   actual[key]=actual[key] or {};table.insert(actual[key],object)
  end
 end
end
for _,node in ipairs(expected) do
 local key=Http:JSONEncode(node.identity);local objects=actual[key]
 assert(objects and #objects>0,"Missing exported instance: "..key)
 local match
 for i,object in ipairs(objects) do
  if node.source==nil or object.Source==node.source then match=i;break end
 end
 assert(match,"Source mismatch: "..key)
 local object=table.remove(objects,match)
 if node.source~=nil then sourceCount+=1 end
 if node.disabled~=nil then assert(object.Disabled==(node.disabled=="true"),"Disabled mismatch: "..key) end
 if node.runContext~=nil then assert(object.RunContext.Value==tonumber(node.runContext),"RunContext mismatch: "..key) end
end
for key,objects in pairs(actual) do assert(#objects==0,"Unexpected exported instance: "..key) end
local archives={}
for _,object in ipairs(game:GetDescendants()) do
 if object:GetAttribute("PotassiumStudioArchive")==true then
  local key=identity(object);archives[key]=archives[key] or {};table.insert(archives[key],object)
 end
end
for _,spec in ipairs(packet.archives) do
 local key=Http:JSONEncode(spec.identity);local objects=archives[key]
 assert(objects and #objects>0,"Missing editable engine archive: "..key)
 local object=table.remove(objects)
 assert(object.ClassName=="Folder" and object:GetAttribute("PotassiumOriginalClass")==spec.originalClass,"Lost archive provenance: "..key)
end
for key,objects in pairs(archives) do assert(#objects==0,"Unexpected engine archive: "..key) end
return {passed=true,instances=#expected,sources=sourceCount,classes=classes,editContext=true,archives=#packet.archives,editorAddedSettings=editorAddedSettings}
'''
    script='local qaOk,qaResult=xpcall(function()\n'+script+'\nend,debug.traceback)\nif not qaOk then qaResult={passed=false,error=tostring(qaResult)} end\nprint("POTASSIUM_STUDIO_QA:"..game:GetService("HttpService"):JSONEncode(qaResult))\n'
    script_path=run/'verify.luau';script_path.write_text(script,encoding='utf-8')
    output=run/'script-output.log';stdout=run/'studio-stdout.log';started=time.monotonic()
    startup=subprocess.STARTUPINFO();startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW;startup.wShowWindow=0
    app=None;report={'passed':False,'host':'Roblox Studio','place':str(args.place),'expected_instances':len(wanted)}
    try:
        with stdout.open('wb') as stream:
            app=subprocess.Popen([args.studio,'--task','RunScript','--localPlaceFile',str(args.place),'--runScriptFile',str(script_path),'--outputFile',str(output),'--quitAfterExecution'],stdout=stream,stderr=subprocess.STDOUT,startupinfo=startup)
            deadline=time.monotonic()+90
            captured=None
            while time.monotonic()<deadline:
                contents=(output.read_text(encoding='utf-8',errors='replace') if output.exists() else '')+'\n'+stdout.read_text(encoding='utf-8',errors='replace')
                for line in contents.splitlines():
                    marker='POTASSIUM_STUDIO_QA:'
                    if marker in line:
                        try:captured=json.JSONDecoder().raw_decode(line.split(marker,1)[1])[0]
                        except json.JSONDecodeError:continue
                if captured is not None:break
                # Studio may return successfully to its updater, which relaunches
                # the same documented task. Only the script marker proves success.
                if app.poll() is not None and app.returncode!=0:break
                time.sleep(.2)
            assert captured is not None,'Studio did not return the QA marker; inspect the local Studio logs'
            assert captured.get('passed') and captured['instances']==len(wanted),captured.get('error',captured)
            app.wait(timeout=15)
            report.update(captured);report['exit_code']=app.returncode
            assert app.returncode==0,app.returncode
    except Exception as error:
        report['passed']=False;report['error']=str(error);raise
    finally:
        if app is not None and app.poll() is None:app.kill();app.wait()
        report.update(seconds=round(time.monotonic()-started,3),log_directory=str(run))
        args.report.write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report))

if __name__=='__main__':main()
