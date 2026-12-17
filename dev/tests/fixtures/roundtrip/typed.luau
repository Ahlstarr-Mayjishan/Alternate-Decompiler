--!strict
local function add(a: number, b: number): number
	local s: number = a + b
	return s
end
local function greet(p: Player?, msg: string)
	local v = Vector3.new(1,2,3)
	print(p, msg, v)
end
return {add = add, greet = greet}
