-- Fixture for dev/tests/bytecode_names_audit.py. Compiled with luau-compile at -g0, -g1 and -g2.
local Counter = {}
Counter.__index = Counter

local function clamp(value: number, low: number, high: number): number
	if value < low then
		return low
	elseif value > high then
		return high
	end
	return value
end

function Counter.new(start: number)
	local self = setmetatable({ total = start, history = {} }, Counter)
	return self
end

function Counter:add(amount: number)
	local before = self.total
	self.total = clamp(before + amount, 0, 100)
	table.insert(self.history, self.total)
	return self.total
end

local defaultStep = 5
local function makeStepper(counter)
	local steps = 0
	return function()
		steps += 1
		return counter:add(defaultStep), steps
	end
end

local stepper = makeStepper(Counter.new(10))
for index = 1, 3 do
	local result, count = stepper()
	print(index, result, count)
end

return Counter
