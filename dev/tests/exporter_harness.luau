local files, folders = {}, {}
local function encode(v)
    if type(v) == "string" then
        return '"' .. v:gsub('\\', '\\\\'):gsub('"', '\\"'):gsub('\n','\\n'):gsub('\r','\\r'):gsub('\t','\\t') .. '"'
    elseif type(v) == "number" or type(v) == "boolean" then return tostring(v)
    elseif v == nil then return "null"
    end
    local result = {}
    if #v > 0 then
        for _, item in ipairs(v) do table.insert(result, encode(item)) end
        return "[" .. table.concat(result, ",") .. "]"
    end
    for key, item in pairs(v) do table.insert(result, encode(key) .. ":" .. encode(item)) end
    return "{" .. table.concat(result, ",") .. "}"
end
local http = {JSONEncode=function(_,v) return encode(v) end, GenerateGUID=function() return "test-run" end}
local all, scripts = {}, {}
local game = {PlaceId=123, GameId=456}
function game:GetService() return http end
function game:GetDescendants() return all end
local function node(name,class,parent,source,hash)
    local n = {Name=name,ClassName=class,Parent=parent,source=source,hash=hash}
    function n:GetFullName()
        if self.Parent == game then return self.Name end
        return self.Parent:GetFullName() .. "." .. self.Name
    end
    function n:GetChildren()
        local result={};for _,item in ipairs(all) do if item.Parent==self then table.insert(result,item) end end;return result
    end
    function n:GetDescendants()
        local result={};local function walk(parent) for _,child in ipairs(parent:GetChildren()) do table.insert(result,child);walk(child) end end;walk(self);return result
    end
    function n:IsDescendantOf(root)
        local current=self.Parent;while current do if current==root then return true end;current=current.Parent end;return false
    end
    table.insert(all,n)
    if class=="Script" or class=="LocalScript" or class=="ModuleScript" then table.insert(scripts,n) end
    return n
end
local service=node("ReplicatedStorage","ReplicatedStorage",game)
local mother=node("Mother","Folder",service)
local father=node("Father","Folder",mother)
for i=1,9 do node(string.format("%02dFail",i),"ModuleScript",father,nil,"fail"..i) end
local main=node("Main","ModuleScript",father,"return 42","main")
local client=node("Client","LocalScript",main,"print('client')","client")
node("Input","ModuleScript",client,"return 'input'","input")
node("Signal","RemoteEvent",main)
node("Worker","Script",main,"print('worker')","worker")
node("Same","ModuleScript",father,"return 7","shared")
node("Same","ModuleScript",father,"return 7","shared")
node("CON / Tiếng Việt","ModuleScript",father,"return 9","unicode")
local function identifyexecutor() return "Potassium", "mock" end
local function getscripts() return table.clone(scripts) end
local function getscripthash(n) return n.hash end
local function decompile(n) if n.source==nil then error("failed to decompile") end return n.source end
local env={decompile=decompile,__AHL_EXPORT_OPTIONS={Headless=true,OutputFormat="legacy",OutputRoot="potassium_native_decompile_123",CooldownSeconds=0}}
local function getgenv() return env end
local function iscclosure(f) return f==decompile end
local function writefile(p,s) files[p]=s end
local function appendfile(p,s) files[p]=(files[p] or "")..s end
local function readfile(p) assert(files[p],p); return files[p] end
local function makefolder(p) folders[p]=true end
local function isfolder(p) return folders[p]==true end
local function isfile(p) return files[p]~=nil end
local task={wait=function() end}
local function warn(...) end
local report=(function()
-- EXPORTER_INSERT
end)()
assert(report.schemaVersion==2)
assert(#report.scripts==#scripts,"Exporter stopped early")
assert(report.stats.failed==9,"Expected nine decompiler failures")
assert(report.stats.stoppedReason==nil)
assert(report.stats.duplicate==1)
local sourcePaths={}
for _,item in ipairs(report.nodes) do
    if item.sourceFile then assert(item.sourceFile:match("^sources/s%d+%.luau$"));sourcePaths[item.sourceFile]=true end
end
print("CAPTURE:"..encode(files))
