-- Export to Blender — 1-Click Roblox Studio Local Plugin
-- Takes all meshes from the selected car/model (or multiple selected cars / folder)
-- and exports them into Blender as separate objects inside their exact original groups.

local HttpService = game:GetService("HttpService")
local Selection = game:GetService("Selection")

local BRIDGE_URL = "http://localhost:28847"
local STUD_TO_METER = 0.28
local STAGING_PREFIX = "_RbxBlendExport_"
local BATCH_SPACING_STUDS = 45

local options = {
	centerAndGround = true,
	includeInvisible = false, -- OFF: keeps all MeshParts (incl. off-state LN lights) + visible Parts; skips invisible hitboxes/Seats
	unitMode = "meters", -- "meters" (0.28) or "studs" (1:1)
}

local isExporting = false
local activeJobId = ""
local activeStaging = nil
local activeOriginalSel = nil
local bridgeOnline = false
local bridgeExportDir = ""
local statusLabel = nil
local bridgeLabel = nil

local CYRILLIC_MAP = {
	["а"] = "a", ["б"] = "b", ["в"] = "v", ["г"] = "g", ["д"] = "d", ["е"] = "e", ["ё"] = "e",
	["ж"] = "zh", ["з"] = "z", ["и"] = "i", ["й"] = "y", ["к"] = "k", ["л"] = "l", ["м"] = "m",
	["н"] = "n", ["о"] = "o", ["п"] = "p", ["р"] = "r", ["с"] = "s", ["т"] = "t", ["у"] = "u",
	["ф"] = "f", ["х"] = "h", ["ц"] = "ts", ["ч"] = "ch", ["ш"] = "sh", ["щ"] = "sch",
	["ъ"] = "", ["ы"] = "y", ["ь"] = "", ["э"] = "e", ["ю"] = "yu", ["я"] = "ya",
	["А"] = "A", ["Б"] = "B", ["В"] = "V", ["Г"] = "G", ["Д"] = "D", ["Е"] = "E", ["Ё"] = "E",
	["Ж"] = "Zh", ["З"] = "Z", ["И"] = "I", ["Й"] = "Y", ["К"] = "K", ["Л"] = "L", ["М"] = "M",
	["Н"] = "N", ["О"] = "O", ["П"] = "P", ["Р"] = "R", ["С"] = "S", ["Т"] = "T", ["У"] = "U",
	["Ф"] = "F", ["Х"] = "H", ["Ц"] = "Ts", ["Ч"] = "Ch", ["Ш"] = "Sh", ["Щ"] = "Sch",
	["Ъ"] = "", ["Ы"] = "Y", ["Ь"] = "", ["Э"] = "E", ["Ю"] = "Yu", ["Я"] = "Ya",
}

local function transliterateAscii(str)
	local out = {}
	for _, code in utf8.codes(str) do
		local ch = utf8.char(code)
		table.insert(out, CYRILLIC_MAP[ch] or ch)
	end
	return table.concat(out)
end

local function sanitizeAlnum(str, maxLen)
	local clean = string.gsub(transliterateAscii(str), "[^%w]", "")
	if clean == "" then
		clean = "Part"
	end
	if #clean > maxLen then
		clean = string.sub(clean, 1, maxLen)
	end
	return clean
end

local function sanitizeSlug(str)
	local clean = string.gsub(transliterateAscii(str), "[^%w%.%-]", "_")
	clean = string.gsub(clean, "_+", "_")
	clean = string.gsub(clean, "^[_.%-]+", "")
	clean = string.gsub(clean, "[_.%-]+$", "")
	return if clean ~= "" then clean else "RobloxModel"
end

local function setStatus(msg)
	print("[Export to Blender] " .. msg)
	if statusLabel then
		statusLabel.Text = msg
	end
end

local function httpJson(method, path, payload)
	local bodyStr = nil
	if payload ~= nil then
		local okEnc, encoded = pcall(function()
			return HttpService:JSONEncode(payload)
		end)
		if not okEnc then
			return false, encoded
		end
		bodyStr = encoded
	end
	local ok, res = pcall(function()
		return HttpService:RequestAsync({
			Url = BRIDGE_URL .. path,
			Method = method,
			Headers = { ["Content-Type"] = "application/json" },
			Body = bodyStr,
		})
	end)
	if not ok or not res or not res.Success then
		return false, tostring(res)
	end
	local okDec, decoded = pcall(function()
		return HttpService:JSONDecode(res.Body)
	end)
	return okDec, decoded
end

local function pingBridge()
	local ok, data = httpJson("GET", "/ping", nil)
	if ok and type(data) == "table" and data.ok == true then
		bridgeOnline = true
		bridgeExportDir = tostring(data.export_dir or "")
	else
		bridgeOnline = false
		bridgeExportDir = ""
	end
	if bridgeLabel then
		bridgeLabel.Text = if bridgeOnline
			then ("Blender Bridge: ONLINE (" .. bridgeExportDir .. ")")
			else "Blender Bridge: OFFLINE (will still export with encoded groups)"
	end
	return bridgeOnline
end

local function isHelperPart(part)
	if part:IsA("Seat") or part:IsA("VehicleSeat") then
		return true
	end
	local low = string.lower(part.Name)
	if low == "#weight" or low == "suncitycollisionhull" or low == "cam" or low == "centre" then
		return true
	end
	-- Keep all MeshParts/Unions (including off-state LN light meshes where Transparency == 1)
	if part.Transparency >= 0.99 and not (part:IsA("MeshPart") or part:IsA("PartOperation")) then
		return true
	end
	return false
end

local function collectVisibleTextures(part)
	local texId = ""
	if part:IsA("MeshPart") and part.TextureID ~= "" then
		texId = part.TextureID
	end
	local decals = {}
	local surfaceApp = nil
	for _, c in ipairs(part:GetChildren()) do
		if c:IsA("Decal") or c:IsA("Texture") then
			if c.Transparency < 0.99 and c.Texture ~= "" then
				table.insert(decals, {
					className = c.ClassName,
					texture = c.Texture,
					face = c.Face.Name,
					transparency = c.Transparency,
					color = { math.round(c.Color3.R * 255), math.round(c.Color3.G * 255), math.round(c.Color3.B * 255) },
				})
			end
		elseif c:IsA("SurfaceAppearance") then
			surfaceApp = {
				colorMap = c.ColorMap,
				normalMap = c.NormalMap,
				roughnessMap = c.RoughnessMap,
				metalnessMap = c.MetalnessMap,
				alphaMode = c.AlphaMode.Name,
			}
		elseif c:IsA("FileMesh") and c.TextureId ~= "" and texId == "" then
			texId = c.TextureId
		end
	end
	local hasTex = (texId ~= "") or (#decals > 0) or (surfaceApp ~= nil)
	return hasTex, texId, decals, surfaceApp
end

local function isStagingName(name)
	return string.sub(name, 1, #STAGING_PREFIX) == STAGING_PREFIX
		or string.sub(name, 1, 15) == "_RbxBlendBatch_"
end

local function resolveTargetModels()
	local targets = {}
	local seen = {}
	local function add(inst)
		if not seen[inst] and not isStagingName(inst.Name) then
			seen[inst] = true
			table.insert(targets, inst)
		end
	end

	for _, inst in ipairs(Selection:Get()) do
		if isStagingName(inst.Name) then
			continue
		end
		if inst:IsA("Folder") then
			local foundChildModel = false
			for _, c in ipairs(inst:GetChildren()) do
				if c:IsA("Model") and not isStagingName(c.Name) then
					add(c)
					foundChildModel = true
				end
			end
			if not foundChildModel then
				add(inst)
			end
		elseif inst:IsA("Model") or inst:IsA("BasePart") then
			add(inst)
		end
	end
	return targets
end

local function collectModelData(root)
	local items = {}
	local collections = {}
	local seenCols = {}

	local function recordCol(path)
		local key = table.concat(path, "\0")
		if not seenCols[key] then
			seenCols[key] = true
			table.insert(collections, table.clone(path))
		end
	end

	local function hasNestedGeo(inst)
		for _, d in ipairs(inst:GetDescendants()) do
			if d:IsA("BasePart") or d:IsA("Model") or d:IsA("Folder") then
				return true
			end
		end
		return false
	end

	local function walk(node, curPath)
		if node:IsA("Model") or node:IsA("Folder") then
			local nextPath = table.clone(curPath)
			table.insert(nextPath, node.Name)
			recordCol(nextPath)
			for _, c in ipairs(node:GetChildren()) do
				walk(c, nextPath)
			end
		elseif node:IsA("BasePart") then
			local hidden = isHelperPart(node)
			local partPath = if #curPath > 0 then table.clone(curPath) else { root.Name }
			recordCol(partPath)
			local hasTex, texId, decals, surfaceApp = collectVisibleTextures(node)
			table.insert(items, {
				part = node,
				path = partPath,
				isHidden = hidden,
				hasTexture = hasTex,
				textureId = texId,
				decals = decals,
				surfaceAppearance = surfaceApp,
			})
			if hasNestedGeo(node) then
				local subPath = table.clone(partPath)
				table.insert(subPath, node.Name)
				recordCol(subPath)
				for _, c in ipairs(node:GetChildren()) do
					walk(c, subPath)
				end
			end
		end
	end

	walk(root, {})
	return items, collections
end

local function computeReferenceCFrame(root, exportItems)
	if not options.centerAndGround then
		return CFrame.identity
	end

	local basisRot = CFrame.identity
	local seat = if root:IsA("VehicleSeat") then root else root:FindFirstChildWhichIsA("VehicleSeat", true)
	if seat then
		local look = seat.CFrame.LookVector
		local flat = Vector3.new(look.X, 0, look.Z)
		if flat.Magnitude > 0.01 then
			flat = flat.Unit
			basisRot = CFrame.fromMatrix(Vector3.zero, flat:Cross(Vector3.yAxis).Unit, Vector3.yAxis, -flat)
		else
			basisRot = seat.CFrame.Rotation
		end
	elseif root:IsA("Model") then
		local look = root:GetPivot().LookVector
		local flat = Vector3.new(look.X, 0, look.Z)
		if flat.Magnitude > 0.01 then
			flat = flat.Unit
			basisRot = CFrame.fromMatrix(Vector3.zero, flat:Cross(Vector3.yAxis).Unit, Vector3.yAxis, -flat)
		end
	end

	local invBasis = basisRot:Inverse()
	local minV = Vector3.new(math.huge, math.huge, math.huge)
	local maxV = Vector3.new(-math.huge, -math.huge, -math.huge)
	for _, item in ipairs(exportItems) do
		local p = item.part
		local rel = invBasis * p.CFrame
		local half = p.Size * 0.5
		local ext = Vector3.new(
			math.abs(rel.XVector.X) * half.X + math.abs(rel.YVector.X) * half.Y + math.abs(rel.ZVector.X) * half.Z,
			math.abs(rel.XVector.Y) * half.X + math.abs(rel.YVector.Y) * half.Y + math.abs(rel.ZVector.Y) * half.Z,
			math.abs(rel.XVector.Z) * half.X + math.abs(rel.YVector.Z) * half.Y + math.abs(rel.ZVector.Z) * half.Z
		)
		local lo = rel.Position - ext
		local hi = rel.Position + ext
		minV = Vector3.new(math.min(minV.X, lo.X), math.min(minV.Y, lo.Y), math.min(minV.Z, lo.Z))
		maxV = Vector3.new(math.max(maxV.X, hi.X), math.max(maxV.Y, hi.Y), math.max(maxV.Z, hi.Z))
	end

	if minV.X == math.huge then
		return CFrame.identity
	end
	local anchor = Vector3.new((minV.X + maxV.X) * 0.5, minV.Y, (minV.Z + maxV.Z) * 0.5)
	return CFrame.new(basisRot:PointToWorldSpace(anchor)) * basisRot
end

local function clonePartClean(part)
	local prev = part.Archivable
	if not prev then
		part.Archivable = true
	end
	local clone = part:Clone()
	if not prev then
		part.Archivable = false
	end
	if not clone or not clone:IsA("BasePart") then
		return nil
	end
	for _, c in ipairs(clone:GetChildren()) do
		if c:IsA("Decal") or c:IsA("Texture") then
			-- Strip disabled/invisible decals (Transparency >= 0.99) so Studio doesn't bake hidden liveries into the OBJ!
			if c.Transparency >= 0.99 then
				c:Destroy()
			end
		elseif not (c:IsA("DataModelMesh") or c:IsA("SurfaceAppearance")) then
			c:Destroy()
		end
	end
	return clone
end

local function encodeToken(carIdx, partIdx, path, partName)
	local prefix = if carIdx ~= nil
		then string.format("Car%02dRxp%04d", carIdx, partIdx)
		else string.format("Rxp%04d", partIdx)
	local segs = { prefix }
	local usedLen = #prefix
	for i = 2, #path do
		local tok = sanitizeAlnum(path[i], 9)
		if usedLen + 3 + #tok > 48 then
			break
		end
		table.insert(segs, tok)
		usedLen += 3 + #tok
	end
	table.insert(segs, sanitizeAlnum(partName, 12))
	return table.concat(segs, "q9q")
end

local function stageOneModel(root, parentContainer, carIdx, batchOffset)
	local allItems, collections = collectModelData(root)
	local exportItems = {}
	for _, item in ipairs(allItems) do
		if not options.includeInvisible and item.isHidden then
			continue
		end
		table.insert(exportItems, item)
	end
	if #exportItems == 0 then
		return nil
	end

	local refCF = computeReferenceCFrame(root, exportItems)
	local parts = {}
	local count = 0

	for idx, item in ipairs(exportItems) do
		local p = item.part
		local clone = clonePartClean(p)
		if clone then
			count += 1
			local relCF = refCF:ToObjectSpace(p.CFrame)
			local x, y, z, r00, r01, r02, r10, r11, r12, r20, r21, r22 = relCF:GetComponents()
			local token = encodeToken(carIdx, count, item.path, p.Name)

			clone.Name = token
			clone.Anchored = true
			clone.CanCollide = false
			clone.CFrame = CFrame.new(batchOffset) * relCF
			if clone.Transparency >= 0.99 then
				clone.Transparency = 0
			end
			clone.Parent = parentContainer

			table.insert(parts, {
				index = count,
				id = if carIdx ~= nil then string.format("Car%02dRxp%04d", carIdx, count) else string.format("Rxp%04d", count),
				token = token,
				name = p.Name,
				path = item.path,
				className = p.ClassName,
				cframe = { x, y, z, r00, r01, r02, r10, r11, r12, r20, r21, r22 },
				size = { p.Size.X, p.Size.Y, p.Size.Z },
				color = { math.round(p.Color.R * 255), math.round(p.Color.G * 255), math.round(p.Color.B * 255) },
				material = p.Material.Name,
				transparency = p.Transparency,
				reflectance = p.Reflectance,
				isHiddenHelper = item.isHidden,
				hasTexture = item.hasTexture,
				meshId = if p:IsA("MeshPart") then p.MeshId else "",
				textureId = item.textureId or "",
				decals = item.decals or {},
				surfaceAppearance = item.surfaceAppearance,
			})
		end
		if idx % 80 == 0 then
			task.wait()
		end
	end

	return {
		carIndex = carIdx or 1,
		rootName = root.Name,
		slug = sanitizeSlug(root.Name),
		batchOffset = { batchOffset.X, batchOffset.Y, batchOffset.Z },
		partCount = count,
		collections = collections,
		parts = parts,
	}
end

local function cleanupStaging(restoreSel)
	if activeStaging and activeStaging.Parent then
		activeStaging:Destroy()
	end
	activeStaging = nil
	for _, c in ipairs(workspace:GetChildren()) do
		if c:IsA("Model") and isStagingName(c.Name) then
			c:Destroy()
		end
	end
	if restoreSel and activeOriginalSel then
		pcall(function()
			Selection:Set(activeOriginalSel)
		end)
	end
	activeOriginalSel = nil
end

local function pollUntilBlenderDone(jobId)
	local startedAt = os.clock()
	while activeJobId == jobId and (os.clock() - startedAt) < 600 do
		task.wait(2.0)
		if activeJobId ~= jobId then
			return
		end
		local ok, data = httpJson("GET", "/status?job=" .. jobId, nil)
		if ok and type(data) == "table" then
			local st = tostring(data.state or "")
			if st == "writing" then
				setStatus(tostring(data.status or "Studio writing .obj... (keep waiting, do not delete staging)"))
			elseif st == "importing" then
				setStatus("Blender is splitting meshes & building exact Collections...")
			elseif st == "done" then
				cleanupStaging(true)
				setStatus("DONE! " .. tostring(data.status or "Imported into Blender with exact Collections."))
				return
			elseif st == "error" then
				cleanupStaging(true)
				setStatus("Blender error: " .. tostring(data.status or "unknown"))
				return
			elseif st == "superseded" then
				return
			end
		end
	end
end

local function exportSelectedNow()
	if isExporting then
		return
	end
	-- Remember original selection BEFORE cleaning up any previous abandoned staging model
	local currentSel = Selection:Get()
	local targets = resolveTargetModels()
	if #targets == 0 then
		setStatus("Select a car or Model in Explorer first.")
		return
	end

	isExporting = true
	cleanupStaging(false)

	local jobId = HttpService:GenerateGUID(false)
	activeJobId = jobId
	activeOriginalSel = currentSel

	local staging = Instance.new("Model")
	local manifest = nil
	local endpoint = "/stage"

	local optsBlock = {
		centerAndGround = options.centerAndGround,
		skipInvisible = not options.includeInvisible,
		unitMode = options.unitMode,
		scale = if options.unitMode == "meters" then STUD_TO_METER else 1.0,
		pivotMode = "part_cframe",
		materialMode = "clean_pbr",
	}

	if #targets == 1 then
		staging.Name = STAGING_PREFIX .. sanitizeSlug(targets[1].Name)
		setStatus("Preparing " .. targets[1].Name .. "...")
		local entry = stageOneModel(targets[1], staging, nil, Vector3.zero)
		if not entry then
			staging:Destroy()
			isExporting = false
			setStatus("No exportable meshes found in " .. targets[1].Name)
			return
		end
		manifest = {
			format = "roblox_blender_export_v1",
			jobId = jobId,
			rootName = entry.rootName,
			slug = entry.slug,
			partCount = entry.partCount,
			options = optsBlock,
			collections = entry.collections,
			parts = entry.parts,
		}
	else
		local batchName = string.format("Fleet_%d_Cars", #targets)
		staging.Name = "_RbxBlendBatch_" .. batchName
		setStatus(string.format("Preparing %d models...", #targets))
		local cars = {}
		local totalParts = 0
		for i, root in ipairs(targets) do
			local entry = stageOneModel(root, staging, i, Vector3.new((i - 1) * BATCH_SPACING_STUDS, 0, 0))
			if entry then
				table.insert(cars, entry)
				totalParts += entry.partCount
			end
		end
		if #cars == 0 then
			staging:Destroy()
			isExporting = false
			setStatus("No exportable meshes found across selected models.")
			return
		end
		endpoint = "/stage-batch"
		manifest = {
			format = "roblox_blender_batch_v2",
			jobId = jobId,
			batchName = batchName,
			carCount = #cars,
			totalPartCount = totalParts,
			options = optsBlock,
			cars = cars,
		}
	end

	staging.Parent = workspace
	activeStaging = staging

	-- Send exact group hierarchy to Blender Bridge (if running)
	local connected = pingBridge()
	if connected then
		httpJson("POST", endpoint, manifest)
	end

	-- Select staging and yield so Studio's C++ exporter sees the tagged staging model (NOT the old selection!)
	Selection:Set({ staging })
	task.wait(0.25)

	if connected then
		setStatus("Save the .obj anywhere — Blender will auto-detect it & auto-clean staging when finished!")
	else
		setStatus("Save the .obj anywhere, then import via Blender -> Sidebar (N) -> Roblox Export.")
	end

	-- NOTE: PluginManager():ExportSelection() is ASYNC in Studio (returns immediately while Save dialog is open!).
	-- Do NOT destroy `staging` here! Let pollUntilBlenderDone clean it up ONLY after Blender finishes importing.
	local expOk, expErr = pcall(function()
		PluginManager():ExportSelection()
	end)

	isExporting = false

	if not expOk then
		cleanupStaging(true)
		setStatus("Export failed: " .. tostring(expErr))
		return
	end

	if connected then
		task.spawn(pollUntilBlenderDone, jobId)
	end
end

-- ============================================================================
-- Minimal 1-Click Toolbar + Optional Compact Options Popup
-- ============================================================================

local toolbar = plugin:CreateToolbar("Export to Blender")

local exportBtn = toolbar:CreateButton(
	"Export Selected",
	"1-click export of selected car(s) to Blender with separate meshes & exact original groups",
	"rbxassetid://6031302931"
)
exportBtn.ClickableWhenViewportHidden = true

local optionsBtn = toolbar:CreateButton(
	"Options",
	"Optional settings for Export to Blender",
	"rbxassetid://6031280882"
)
optionsBtn.ClickableWhenViewportHidden = true

local widgetInfo = DockWidgetPluginGuiInfo.new(Enum.InitialDockState.Float, false, false, 300, 260, 260, 220)
local widget = plugin:CreateDockWidgetPluginGuiAsync("ExportToBlenderOptions", widgetInfo)
widget.Title = "Export to Blender — Options"

local frame = Instance.new("Frame")
frame.Size = UDim2.fromScale(1, 1)
frame.BorderSizePixel = 0
frame.Parent = widget

local pad = Instance.new("UIPadding")
pad.PaddingTop = UDim.new(0, 12)
pad.PaddingBottom = UDim.new(0, 12)
pad.PaddingLeft = UDim.new(0, 12)
pad.PaddingRight = UDim.new(0, 12)
pad.Parent = frame

local layout = Instance.new("UIListLayout")
layout.Padding = UDim.new(0, 8)
layout.SortOrder = Enum.SortOrder.LayoutOrder
layout.Parent = frame

local function makeBtn(text, isPrimary)
	local b = Instance.new("TextButton")
	b.Size = UDim2.new(1, 0, 0, if isPrimary then 36 else 30)
	b.BorderSizePixel = 0
	b.Font = if isPrimary then Enum.Font.GothamBold else Enum.Font.GothamMedium
	b.Text = text
	b.TextSize = 13
	b.TextColor3 = Color3.new(1, 1, 1)
	b.BackgroundColor3 = if isPrimary then Color3.fromRGB(10, 132, 255) else Color3.fromRGB(48, 48, 52)
	b.Parent = frame
	local c = Instance.new("UICorner")
	c.CornerRadius = UDim.new(0, 8)
	c.Parent = b
	return b
end

local runNowBtn = makeBtn("Export Selected Car(s)", true)
local invisBtn = makeBtn("Include Invisible Parts: OFF", false)
local unitBtn = makeBtn("Scale: Meters (0.28 m/stud)", false)
local centerBtn = makeBtn("Center & Ground Car: ON", false)

bridgeLabel = Instance.new("TextLabel")
bridgeLabel.Size = UDim2.new(1, 0, 0, 28)
bridgeLabel.BackgroundTransparency = 1
bridgeLabel.Font = Enum.Font.Gotham
bridgeLabel.TextSize = 11
bridgeLabel.TextWrapped = true
bridgeLabel.TextXAlignment = Enum.TextXAlignment.Left
bridgeLabel.Text = "Checking Blender Bridge..."
bridgeLabel.Parent = frame

statusLabel = Instance.new("TextLabel")
statusLabel.Size = UDim2.new(1, 0, 0, 38)
statusLabel.BackgroundTransparency = 1
statusLabel.Font = Enum.Font.Gotham
statusLabel.TextSize = 11
statusLabel.TextWrapped = true
statusLabel.TextXAlignment = Enum.TextXAlignment.Left
statusLabel.Text = "Select any car and click 'Export Selected' on the toolbar."
statusLabel.Parent = frame

local function applyTheme()
	local isDark = true
	pcall(function()
		isDark = settings().Studio.Theme.Name == "Dark"
	end)
	frame.BackgroundColor3 = if isDark then Color3.fromRGB(24, 24, 26) else Color3.fromRGB(242, 242, 247)
	local fg = if isDark then Color3.fromRGB(235, 235, 240) else Color3.fromRGB(20, 20, 24)
	local sec = if isDark then Color3.fromRGB(155, 155, 162) else Color3.fromRGB(90, 90, 98)
	statusLabel.TextColor3 = fg
	bridgeLabel.TextColor3 = sec
	local btnBg = if isDark then Color3.fromRGB(44, 44, 48) else Color3.fromRGB(220, 220, 226)
	for _, b in ipairs({ invisBtn, unitBtn, centerBtn }) do
		b.BackgroundColor3 = btnBg
		b.TextColor3 = fg
	end
end

invisBtn.Activated:Connect(function()
	options.includeInvisible = not options.includeInvisible
	invisBtn.Text = "Include Invisible Parts: " .. (if options.includeInvisible then "ON" else "OFF")
end)

unitBtn.Activated:Connect(function()
	options.unitMode = if options.unitMode == "meters" then "studs" else "meters"
	unitBtn.Text = if options.unitMode == "meters" then "Scale: Meters (0.28 m/stud)" else "Scale: Roblox Studs (1:1)"
end)

centerBtn.Activated:Connect(function()
	options.centerAndGround = not options.centerAndGround
	centerBtn.Text = "Center & Ground Car: " .. (if options.centerAndGround then "ON" else "OFF")
end)

runNowBtn.Activated:Connect(function()
	task.spawn(exportSelectedNow)
end)

exportBtn.Click:Connect(function()
	task.spawn(exportSelectedNow)
end)

optionsBtn.Click:Connect(function()
	widget.Enabled = not widget.Enabled
	optionsBtn:SetActive(widget.Enabled)
	if widget.Enabled then
		task.spawn(pingBridge)
	end
end)

local themeConn = settings().Studio.ThemeChanged:Connect(applyTheme)
plugin.Unloading:Connect(function()
	activeJobId = ""
	cleanupStaging(false)
	themeConn:Disconnect()
end)

applyTheme()
task.spawn(pingBridge)
