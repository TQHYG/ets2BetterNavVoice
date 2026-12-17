import fs from "node:fs";
import path from "node:path";
import readline from "node:readline";
import { fileURLToPath } from "node:url";
import RBush from "rbush";
import WebSocket from "ws";

import {
    executeMultiRoute,
    findBestStartConfiguration,
    getClosestNodes,
    isCoordInYard,
    isCoordNearYard,
} from "~/assets/utils/routing/routeExecution";
import {
    generateDirectionsList,
    type DirectionStep,
} from "~/assets/utils/routing/directions";
import { TypedNodeCoordsMap } from "~/assets/utils/routing/TypedNodeCoordsMap";
import {
    buildRouteStatsCache,
    simplifyPath,
    smoothPath,
    type WorkerCityArea,
} from "~/assets/utils/routing/routeStats";
import {
    getBusJobState,
    getGameState,
    getJobState,
    getNavigationState,
    getTruckState,
} from "~/assets/utils/telemetry/helpers";
import {
    DEVIATION_THRESHOLD_SQ,
    getSignedAngle,
    getSqDistToSegment,
    getSquaredDist,
} from "~/assets/utils/map/maths";
import { convertEts2ToGeo } from "~/assets/utils/map/converters";
import type {
    NodeIndexItem,
    RoadEdge,
    TelemetryPacket,
    YardPolygonItem,
} from "~/types";

type RouteMode = "best" | "shortest" | "scenic";

interface ScsCityArea {
    uid: string;
    type: number;
    x: number;
    y: number;
    width: number;
    height: number;
    hidden: boolean;
}

interface ScsCity {
    token: string;
    name: string;
    countryToken: string;
    population: number;
    x: number;
    y: number;
    areas?: ScsCityArea[];
}

interface GeoJsonFeature {
    type: "Feature";
    geometry: {
        type: string;
        coordinates: any;
    };
    properties: Record<string, any>;
}

interface GeoJsonCollection {
    type: "FeatureCollection";
    features: GeoJsonFeature[];
}

interface MapScaleConfig {
    ruralScale: number;
    urbanScale: number;
    hasUkRule: boolean;
}

interface RealCompanyModFallback {
    [companyId: string]: {
        name?: string;
        sort_name?: string;
        trailer_look?: string;
    };
}

interface UpcomingTurnOutput {
    id: number;
    type: DirectionStep["type"];
    exitCount: number;
    distanceMeters: number;
    gapToNextMeters: number | null;
}

interface BridgeSnapshot {
    ts: number;
    bridgeReady: boolean;
    wsConnected: boolean;
    gameConnected: boolean;
    paused: boolean;
    hasActiveJob: boolean;
    sourceCity: string;
    sourceCompany: string;
    destinationCity: string;
    destinationCompany: string;
    speedKmh: number;
    speedLimitKmh: number;
    fuelLiters: number;
    fuelCapacityLiters: number;
    fuelRangeKm: number;
    restStopMinutes: number;
    scale: number;
    routeActive: boolean;
    routeRemainingKm: number;
    etaMinutes: number;
    rerouted: boolean;
    arrived: boolean;
    upcomingTurns: UpcomingTurnOutput[];
}

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const PROJECT_ROOT = path.resolve(__dirname, "..");
const DATA_DIR = process.env.ETS2_DATA_DIR
    ? path.resolve(process.env.ETS2_DATA_DIR)
    : path.join(PROJECT_ROOT, "data", "ets2");
const WS_URL = process.env.TELEMETRY_WS_URL || "ws://127.0.0.1:30001";
const INTERVAL_MS = Math.max(
    50,
    Number.parseInt(process.env.BRIDGE_INTERVAL_MS || "200", 10) || 200,
);
let activeRouteMode: RouteMode =
    (process.env.ROUTE_MODE as RouteMode) || "best";

function logErr(msg: string) {
    process.stderr.write(`[bridge] ${msg}\n`);
}

function readJsonSafe<T>(filePath: string): T | null {
    try {
        if (!fs.existsSync(filePath)) return null;
        return JSON.parse(fs.readFileSync(filePath, "utf8")) as T;
    } catch (err) {
        logErr(`Failed to parse JSON ${filePath}: ${err}`);
        return null;
    }
}

function toArrayBuffer(buf: Buffer): ArrayBuffer {
    return buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength);
}

// --- Graph & Map Data State ---
let bridgeReady = false;
let adjacency = new Map<number, RoadEdge[]>();
let geometryF32: Float32Array | null = null;
let nodeCoordsMap: TypedNodeCoordsMap | null = null;
let nodeCoordsLookup = new Map<number, [number, number]>();
const nodeTree = new RBush<NodeIndexItem>();
const yardTree = new RBush<YardPolygonItem>();

let citiesData: ScsCity[] = [];
let cityAreas: WorkerCityArea[] = [];
let companiesData: GeoJsonCollection | null = null;
let busStopsData: GeoJsonCollection | null = null;
let realCompanyMapping: RealCompanyModFallback | null = null;
let scaleConfig: MapScaleConfig = {
    ruralScale: 19,
    urbanScale: 3,
    hasUkRule: true,
};
let ownedDlcs: number[] = [];

function loadMapAndGraphData(): boolean {
    const graphPath = path.join(DATA_DIR, "roadnetwork", "graph.bin");
    const geomPath = path.join(DATA_DIR, "roadnetwork", "geometry.bin");

    if (!fs.existsSync(graphPath) || !fs.existsSync(geomPath)) {
        logErr(
            `Missing roadnetwork binaries in ${DATA_DIR}. Run setup_update.bat first.`,
        );
        return false;
    }

    const t0 = Date.now();
    const graphBuf = fs.readFileSync(graphPath);
    const geomBuf = fs.readFileSync(geomPath);

    const graphF32 = new Float32Array(toArrayBuffer(graphBuf));
    geometryF32 = new Float32Array(toArrayBuffer(geomBuf));

    adjacency = new Map();
    const uniqueNodes = new Map<number, { id: number; lng: number; lat: number }>();
    const dlcSet = new Set<number>([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]);

    const isV2 = graphF32[0] === -2;
    const startOffset = isV2 ? 4 : 0;
    const stride = isV2 ? graphF32[2]! : 12;

    let maxNodeId = 0;
    for (let i = startOffset; i < graphF32.length; i += stride) {
        const u = graphF32[i]!;
        const v = graphF32[i + 1]!;
        const w = graphF32[i + 2]!;
        const hIn = graphF32[i + 3]!;
        const hOut = graphF32[i + 4]!;
        const isFerry = graphF32[i + 5] === 1;
        const requiredDlc = graphF32[i + 6] ?? 0;
        const vPrefabId = graphF32[i + 7];
        const startIndex = graphF32[i + 8]!;
        const pointCount = graphF32[i + 9]!;
        const maneuverType = graphF32[i + 10]!;
        const exitNumber = graphF32[i + 11]!;
        const roadTier = isV2 ? graphF32[i + 12] ?? 0 : 0;

        if (requiredDlc > 0) dlcSet.add(requiredDlc);

        let edges = adjacency.get(u);
        if (!edges) {
            edges = [];
            adjacency.set(u, edges);
        }
        edges.push({
            to: v,
            weight: w,
            hIn,
            hOut,
            isFerry,
            requiredDlc,
            vPrefabId,
            startIndex,
            pointCount,
            maneuverType,
            exitNumber,
            roadTier,
        });

        if (!uniqueNodes.has(u)) {
            const lng = geometryF32[startIndex]!;
            const lat = geometryF32[startIndex + 1]!;
            uniqueNodes.set(u, { id: u, lng, lat });
            if (u > maxNodeId) maxNodeId = u;
        }
        if (!uniqueNodes.has(v)) {
            const lastIdx = startIndex + (pointCount - 1) * 2;
            const lng = geometryF32[lastIdx]!;
            const lat = geometryF32[lastIdx + 1]!;
            uniqueNodes.set(v, { id: v, lng, lat });
            if (v > maxNodeId) maxNodeId = v;
        }
    }

    ownedDlcs = Array.from(dlcSet);

    const flatCoords = new Float64Array((maxNodeId + 1) * 2);
    const nodeItems: NodeIndexItem[] = [];
    nodeCoordsLookup = new Map();

    for (const node of uniqueNodes.values()) {
        flatCoords[node.id * 2] = node.lng;
        flatCoords[node.id * 2 + 1] = node.lat;
        nodeCoordsLookup.set(node.id, [node.lng, node.lat]);
        nodeItems.push({
            minX: node.lng,
            minY: node.lat,
            maxX: node.lng,
            maxY: node.lat,
            id: node.id,
            coord: [node.lng, node.lat],
        });
    }

    nodeCoordsMap = new TypedNodeCoordsMap(flatCoords);
    nodeTree.clear();
    nodeTree.load(nodeItems);

    const cities = readJsonSafe<ScsCity[]>(
        path.join(DATA_DIR, "map-data", "cities.json"),
    );
    if (cities) {
        citiesData = cities;
        cityAreas = [];
        for (const city of citiesData) {
            if (city.areas && city.areas.length > 0) {
                for (const area of city.areas) {
                    cityAreas.push({
                        minX: area.x - area.width / 2,
                        maxX: area.x + area.width / 2,
                        minZ: area.y - area.height / 2,
                        maxZ: area.y + area.height / 2,
                    });
                }
            }
        }
    }

    companiesData = readJsonSafe<GeoJsonCollection>(
        path.join(DATA_DIR, "map-data", "companies.geojson"),
    );
    busStopsData = readJsonSafe<GeoJsonCollection>(
        path.join(DATA_DIR, "map-data", "bus-stops.geojson"),
    );
    realCompanyMapping = readJsonSafe<RealCompanyModFallback>(
        path.join(DATA_DIR, "map-data", "RealCompaniesModVanillaMapping.json"),
    );

    const loadedScale = readJsonSafe<MapScaleConfig>(
        path.join(DATA_DIR, "map-data", "scale.json"),
    );
    if (loadedScale) {
        scaleConfig = loadedScale;
    }

    const yardsGeo = readJsonSafe<GeoJsonCollection>(
        path.join(DATA_DIR, "map-data", "yards.geojson"),
    );
    const yardItems: YardPolygonItem[] = [];
    if (yardsGeo?.features) {
        for (const f of yardsGeo.features) {
            const ring = f.geometry?.coordinates?.[0] as
                | [number, number][]
                | undefined;
            if (!Array.isArray(ring) || ring.length < 3) continue;
            let minX = Infinity,
                minY = Infinity,
                maxX = -Infinity,
                maxY = -Infinity;
            for (const [lng, lat] of ring) {
                if (lng < minX) minX = lng;
                if (lng > maxX) maxX = lng;
                if (lat < minY) minY = lat;
                if (lat > maxY) maxY = lat;
            }
            yardItems.push({ minX, minY, maxX, maxY, ring });
        }
    }
    yardTree.clear();
    yardTree.load(yardItems);

    bridgeReady = true;
    logErr(
        `Loaded ETS2 graph: ${uniqueNodes.size} nodes, ${yardItems.length} yards, ${citiesData.length} cities in ${Date.now() - t0}ms`,
    );
    return true;
}

// --- Destination Lookup (mirrors upstream CityData.ts) ---
function getCityGeoCoordinates(tokenId: string): [number, number] | null {
    if (!tokenId || citiesData.length === 0) return null;
    const searchToken = tokenId.toLowerCase().trim();
    const city = citiesData.find((c) => c.token.toLowerCase() === searchToken);
    if (!city) return null;
    return convertEts2ToGeo(city.x, city.y);
}

function getCityNameFromToken(tokenId: string): string | null {
    if (!tokenId || citiesData.length === 0) return null;
    const safeToken = tokenId.toLowerCase().trim();
    const city = citiesData.find(
        (c) => c.token.toLowerCase().trim() === safeToken,
    );
    return city?.name ?? null;
}

function findJobWaypoints(
    activeJobType: string,
    cityTarget: string,
    companyTarget: string,
    busStages: { destinationStopId: string }[],
): [number, number][] {
    if (activeJobType === "Bus" && busStages.length > 0 && busStopsData) {
        const coords: [number, number][] = [];
        for (const stage of busStages) {
            const cityName = getCityNameFromToken(stage.destinationStopId);
            const stop = busStopsData.features.find(
                (f) => f.properties?.poiName === cityName,
            );
            if (stop && Array.isArray(stop.geometry?.coordinates)) {
                coords.push([
                    stop.geometry.coordinates[0],
                    stop.geometry.coordinates[1],
                ]);
            }
        }
        if (coords.length > 0) return coords;
    }

    const cityCoords = getCityGeoCoordinates(cityTarget);
    if (!cityCoords) return [];
    if (!companiesData || !companyTarget) return [cityCoords];

    const safeCompanyName = companyTarget.toLowerCase().trim();
    let vanillaId: string | undefined;
    if (realCompanyMapping) {
        vanillaId = Object.keys(realCompanyMapping).find((key) => {
            const entry = realCompanyMapping![key];
            return (
                entry?.sort_name &&
                safeCompanyName.includes(entry.sort_name.toLowerCase().trim())
            );
        });
    }

    const candidates = companiesData.features.filter((f) => {
        const p = f.properties;
        return (
            p?.poiType === "company" &&
            p?.sprite &&
            (String(p.sprite).toLowerCase().trim() === safeCompanyName ||
                (vanillaId && String(p.sprite).includes(vanillaId)))
        );
    });

    if (candidates.length === 0) {
        return [cityCoords];
    }

    let best: GeoJsonFeature | null = null;
    let minDistSq = Infinity;
    for (const c of candidates) {
        const [lng, lat] = c.geometry.coordinates as [number, number];
        const dx = lng - cityCoords[0];
        const dy = lat - cityCoords[1];
        const dSq = dx * dx + dy * dy;
        if (dSq < minDistSq) {
            minDistSq = dSq;
            best = c;
        }
    }

    if (best) {
        const [lng, lat] = best.geometry.coordinates as [number, number];
        return [[lng, lat]];
    }
    return [cityCoords];
}

function findCandidateNodes(target: [number, number]): number[] {
    const nearYard = isCoordNearYard(target, yardTree);
    for (const radius of [0.001, 0.003, 0.015, 0.05, 0.1]) {
        const r = nearYard ? Math.max(radius, 0.004) : radius;
        const limit = nearYard ? 15 : 5;
        const nodes = getClosestNodes(target, limit, r, nodeTree);
        if (nodes.length > 0) return nodes;
    }
    return [];
}

// --- Live Telemetry & Active Route State ---
let wsConnected = false;
let gameConnected = false;
let paused = false;

let lastPosition: [number, number] | null = null;
let headingOffset = 0;
let speedSamples: number[] = [];
const MAX_SPEED_SAMPLES = 600;

let truckCoords: [number, number] | null = null;
let truckHeading = 0;
let avgSpeed = 80;
let speedKmh = 0;
let speedLimitKmh = 0;
let fuelLiters = 0;
let fuelCapacityLiters = 0;
let fuelRangeKm = 0;
let restStopMinutes = 0;
let currentScale = 19;

let hasActiveJob = false;
let activeJobType = "None";
let sourceCity = "";
let sourceCompany = "";
let destinationCity = "";
let destinationCompany = "";
let currentJobKey = "";
let currentWaypoints: [number, number][] = [];

let routeActive = false;
let isYardStart = false;
let currentRoutePath: [number, number][] | null = null;
let routeStatsCache: Float32Array | null = null;
let currentRouteIndex = 0;
let fullRouteDirections: DirectionStep[] = [];
let routeRemainingKm = 0;
let etaMinutes = 0;
let currentKmOnRoute = 0;

let lastRecalcTime = 0;
let pendingReroutedFlag = false;
let pendingArrivedFlag = false;

function clearRouteState() {
    routeActive = false;
    isYardStart = false;
    currentRoutePath = null;
    routeStatsCache = null;
    currentRouteIndex = 0;
    fullRouteDirections = [];
    routeRemainingKm = 0;
    etaMinutes = 0;
    currentKmOnRoute = 0;
}

function enrichDirections(
    steps: DirectionStep[],
    nodeSequence: number[],
    nodeKms: Float32Array,
): DirectionStep[] {
    // 1) Upgrade sharp turns where angle > 115 deg
    const nodePosIdx = new Map<number, number>();
    for (let i = 0; i < nodeSequence.length; i++) {
        nodePosIdx.set(nodeSequence[i]!, i);
    }

    for (const step of steps) {
        if (step.type === "left" || step.type === "right") {
            const idx = nodePosIdx.get(step.id);
            if (idx !== undefined && idx > 0 && idx < nodeSequence.length - 1) {
                const prevCoord = nodeCoordsLookup.get(nodeSequence[idx - 1]!);
                const currCoord = nodeCoordsLookup.get(nodeSequence[idx]!);
                const nextCoord = nodeCoordsLookup.get(nodeSequence[idx + 1]!);
                if (prevCoord && currCoord && nextCoord) {
                    const angle = getSignedAngle(prevCoord, currCoord, nextCoord);
                    if (Math.abs(angle) >= 115) {
                        step.type =
                            step.type === "left" ? "sharp-left" : "sharp-right";
                    }
                }
            }
        }
    }

    // 2) Inject ferry boarding steps if route crosses a ferry edge
    const ferrySteps: DirectionStep[] = [];
    let inFerry = false;
    for (let i = 0; i < nodeSequence.length - 1; i++) {
        const u = nodeSequence[i]!;
        const v = nodeSequence[i + 1]!;
        const edge = adjacency.get(u)?.find((e) => e.to === v);
        if (edge?.isFerry) {
            if (!inFerry) {
                inFerry = true;
                const alreadyExists = steps.some(
                    (s) =>
                        s.type === "ferry" &&
                        Math.abs((s.cumulativeKm ?? 0) - (nodeKms[i] ?? 0)) < 0.2,
                );
                if (!alreadyExists) {
                    ferrySteps.push({
                        id: u,
                        type: "ferry",
                        text: "Take the ferry",
                        voiceKey: "ferry",
                        distance: 0,
                        cumulativeKm: nodeKms[i] ?? 0,
                        exitCumulativeKm: nodeKms[i + 1] ?? nodeKms[i] ?? 0,
                        coords: nodeCoordsLookup.get(u) || [0, 0],
                        exitCoords: nodeCoordsLookup.get(v) || [0, 0],
                        exitCount: 0,
                    });
                }
            }
        } else {
            inFerry = false;
        }
    }

    if (ferrySteps.length > 0) {
        const combined = [...steps, ...ferrySteps];
        combined.sort((a, b) => {
            if (a.type === "depart") return -1;
            if (b.type === "depart") return 1;
            if (a.type === "destination") return 1;
            if (b.type === "destination") return -1;
            return (a.cumulativeKm ?? 0) - (b.cumulativeKm ?? 0);
        });
        return combined;
    }

    return steps;
}

function calculateRouteToWaypoints(
    waypoints: [number, number][],
    isReroute: boolean,
): boolean {
    if (!bridgeReady || !nodeCoordsMap || !truckCoords || waypoints.length === 0) {
        return false;
    }

    const startConfig = findBestStartConfiguration(
        adjacency,
        nodeCoordsMap,
        nodeTree,
        yardTree,
        truckCoords,
        truckHeading,
        50,
    );
    if (!startConfig) {
        logErr("Could not snap truck to road network.");
        return false;
    }

    const waypointsNodeGroups: number[][] = [];
    for (const wp of waypoints) {
        const candidates = findCandidateNodes(wp);
        if (candidates.length === 0) {
            logErr(`No road nodes found near waypoint [${wp[0]}, ${wp[1]}]`);
            return false;
        }
        waypointsNodeGroups.push(candidates);
    }

    const multiResult = executeMultiRoute(
        {
            startId: startConfig.fromId,
            waypointsCoords: waypoints,
            waypointsNodeGroups,
            heading: truckHeading,
            startType: startConfig.type as "road" | "yard",
            ownedDlcs,
            selectedGame: "ets2",
            sdkScale: currentScale,
            avgSpeed,
            routeMode: activeRouteMode,
        },
        adjacency,
        nodeCoordsMap,
        geometryF32,
        yardTree,
    );

    if (!multiResult || multiResult.combinedPathCoords.length < 2) {
        logErr("Route calculation returned no path.");
        return false;
    }

    const simplified = simplifyPath(multiResult.combinedPathCoords, 0.000001);
    const smoothed = smoothPath(simplified, 2);

    const stats = buildRouteStatsCache(
        smoothed,
        cityAreas,
        "ets2",
        avgSpeed,
        scaleConfig,
        multiResult.combinedNodeSequence,
        adjacency,
        activeRouteMode,
    );

    const nodeSeq = multiResult.combinedNodeSequence;
    const nodeKms = new Float32Array(nodeSeq.length);
    for (let i = 0; i < nodeSeq.length; i++) {
        const nodePos = nodeCoordsMap.get(nodeSeq[i]!);
        if (!nodePos) continue;
        let minDistSq = Infinity;
        let bestIdx = 0;
        for (let j = 0; j < smoothed.length; j++) {
            const pt = smoothed[j]!;
            const dSq =
                (pt[0] - nodePos[0]) * (pt[0] - nodePos[0]) +
                (pt[1] - nodePos[1]) * (pt[1] - nodePos[1]);
            if (dSq < minDistSq) {
                minDistSq = dSq;
                bestIdx = j;
            }
        }
        nodeKms[i] = stats[bestIdx * 3]!;
    }

    const sequenceManeuvers = new Int8Array(nodeSeq.length);
    const sequenceExits = new Int8Array(nodeSeq.length);
    for (let i = 0; i < nodeSeq.length - 1; i++) {
        const u = nodeSeq[i]!;
        const v = nodeSeq[i + 1]!;
        const road = adjacency.get(u)?.find((e) => e.to === v);
        let maneuverType = road ? road.maneuverType || 0 : 0;
        let exitNum = road ? road.exitNumber || 0 : 0;
        if (maneuverType === 3 && exitNum === -3) exitNum = 1;
        sequenceManeuvers[i] = maneuverType;
        sequenceExits[i] = exitNum;
    }

    const rawSteps = generateDirectionsList(
        nodeSeq,
        nodeKms,
        sequenceManeuvers,
        sequenceExits,
        nodeCoordsLookup,
    );

    fullRouteDirections = enrichDirections(rawSteps, nodeSeq, nodeKms);
    currentRoutePath = smoothed;
    routeStatsCache = stats;
    currentRouteIndex = 0;
    currentKmOnRoute = 0;
    isYardStart = startConfig.type === "yard";
    routeActive = true;

    const lastIdx = (smoothed.length - 1) * 3;
    routeRemainingKm = Math.max(0, Math.round(stats[lastIdx] ?? 0));
    const totalGameHours = stats[lastIdx + 1] ?? 0;
    etaMinutes = Math.max(0, Math.round(totalGameHours * 60));

    if (isReroute) {
        pendingReroutedFlag = true;
    }
    return true;
}

function updateRouteProgress() {
    if (!routeActive || !currentRoutePath || !routeStatsCache || !truckCoords) {
        return;
    }
    const pathPts = currentRoutePath;
    if (pathPts.length < 2) return;

    let bestIndex = Math.min(currentRouteIndex, pathPts.length - 2);
    let minSqDist = Infinity;
    const searchLimit = Math.min(pathPts.length - 1, bestIndex + 500);
    const startSearch = Math.max(0, bestIndex - 5);

    for (let i = startSearch; i < searchLimit; i++) {
        const distSq = getSqDistToSegment(
            truckCoords,
            pathPts[i]!,
            pathPts[i + 1]!,
        );
        if (distSq < minSqDist) {
            minSqDist = distSq;
            bestIndex = i;
        }
    }

    currentRouteIndex = bestIndex;

    // Check arrival
    const distToEndSq = getSquaredDist(truckCoords, pathPts[pathPts.length - 1]!);
    if (distToEndSq < 0.00005) {
        pendingArrivedFlag = true;
        clearRouteState();
        return;
    }

    const lastIdx = (pathPts.length - 1) * 3;
    const currentIdx = bestIndex * 3;
    const nextIdx = (bestIndex + 1) * 3;

    const segA = pathPts[bestIndex]!;
    const segB = pathPts[bestIndex + 1]!;
    const segLenSq = getSquaredDist(segA, segB);
    let segT = 0;
    if (segLenSq > 0) {
        segT =
            ((truckCoords[0] - segA[0]) * (segB[0] - segA[0]) +
                (truckCoords[1] - segA[1]) * (segB[1] - segA[1])) /
            segLenSq;
        segT = Math.max(0, Math.min(1, segT));
    }

    const currentKm =
        (routeStatsCache[currentIdx] ?? 0) +
        ((routeStatsCache[nextIdx] ?? 0) - (routeStatsCache[currentIdx] ?? 0)) *
            segT;
    currentKmOnRoute = currentKm;

    const totalKm = routeStatsCache[lastIdx] ?? 0;
    const totalGameHours = routeStatsCache[lastIdx + 1] ?? 0;
    const currentGameHours = routeStatsCache[currentIdx + 1] ?? 0;

    routeRemainingKm = Math.max(0, Math.round(totalKm - currentKm));
    etaMinutes = Math.max(
        0,
        Math.round((totalGameHours - currentGameHours) * 60),
    );

    // Advance passed maneuvers
    while (fullRouteDirections.length > 1) {
        const upcomingTurn = fullRouteDirections[1]!;
        if (upcomingTurn.cumulativeKm === undefined) break;
        const targetExitKm =
            upcomingTurn.exitCumulativeKm !== undefined
                ? upcomingTurn.exitCumulativeKm
                : upcomingTurn.cumulativeKm;
        const distToExit = targetExitKm - currentKm;
        const threshold = upcomingTurn.type === "destination" ? 0.02 : 0.05;
        if (distToExit < threshold) {
            fullRouteDirections.shift();
        } else {
            break;
        }
    }

    // Deviation detection
    let activeThreshold = DEVIATION_THRESHOLD_SQ;
    const inYard = isCoordInYard(truckCoords, yardTree);
    if (inYard) {
        activeThreshold = 0.05;
    } else if (isYardStart) {
        if (bestIndex > 0) {
            isYardStart = false;
        } else {
            activeThreshold = 0.005;
        }
    }

    if (minSqDist > activeThreshold) {
        const now = Date.now();
        if (now - lastRecalcTime >= 5000 && currentWaypoints.length > 0) {
            lastRecalcTime = now;
            logErr("Deviation detected, recalculating route...");
            calculateRouteToWaypoints(currentWaypoints, true);
        }
    }
}

function buildUpcomingTurns(): UpcomingTurnOutput[] {
    if (!routeActive || fullRouteDirections.length <= 1) return [];

    const effScale = currentScale > 0 ? currentScale : scaleConfig.ruralScale;
    const turns: UpcomingTurnOutput[] = [];
    const upcomingSteps = fullRouteDirections.slice(1, 6); // next 3~5 turns

    for (let i = 0; i < upcomingSteps.length; i++) {
        const step = upcomingSteps[i]!;
        const stepKm = step.cumulativeKm ?? currentKmOnRoute;
        const distKm = Math.max(0, stepKm - currentKmOnRoute);
        const distanceMeters = Math.max(
            0,
            Math.round((distKm * 1000) / effScale),
        );

        let gapToNextMeters: number | null = null;
        if (i + 1 < upcomingSteps.length) {
            const nextStep = upcomingSteps[i + 1]!;
            const nextKm = nextStep.cumulativeKm ?? stepKm;
            const gapKm = Math.max(0, nextKm - stepKm);
            gapToNextMeters = Math.round((gapKm * 1000) / effScale);
        }

        turns.push({
            id: step.id,
            type: step.type,
            exitCount: step.exitCount ?? 0,
            distanceMeters,
            gapToNextMeters,
        });
    }

    return turns;
}

function handleTelemetryPacket(data: TelemetryPacket) {
    const gState = getGameState(data);
    const isEts2 = (data.game || "").toLowerCase() === "ets2";
    gameConnected = gState.gameConnected && isEts2;
    paused = Boolean(data.paused);

    if (!gameConnected) {
        clearRouteState();
        hasActiveJob = false;
        currentJobKey = "";
        currentWaypoints = [];
        return;
    }

    currentScale = gState.scale > 0 ? gState.scale : scaleConfig.ruralScale;

    const tState = getTruckState(
        data,
        lastPosition,
        "ets2",
        headingOffset,
        speedSamples,
        MAX_SPEED_SAMPLES,
    );
    truckCoords = tState.truckCoords;
    truckHeading = tState.truckHeading;
    headingOffset = tState.headingOffset;
    avgSpeed = tState.avgSpeed;
    speedKmh = tState.truckSpeed;
    fuelLiters = tState.fuel;
    fuelCapacityLiters = Math.round(tState.fuelCapacity || 0);
    fuelRangeKm = tState.fuelRange;
    lastPosition = truckCoords;

    const nState = getNavigationState(data);
    speedLimitKmh = nState.speedLimit;
    restStopMinutes = Math.max(0, Math.round(nState.restStopMinutes || 0));

    const jState = getJobState(data);
    const bState = getBusJobState(data);

    hasActiveJob = jState.hasActiveJob;
    activeJobType = jState.activeJobType;
    sourceCity = jState.sourceCityName || "";
    sourceCompany = jState.sourceCompanyName || "";
    destinationCity = jState.destinationCityName || jState.cityTarget || "";
    destinationCompany =
        jState.destinationCompanyName || jState.companyTarget || "";

    if (hasActiveJob && jState.cityTarget) {
        const jobKey = `${jState.activeJobType}|${jState.cityTarget}|${jState.companyTarget}`;
        if (jobKey !== currentJobKey) {
            currentJobKey = jobKey;
            currentWaypoints = findJobWaypoints(
                jState.activeJobType,
                jState.cityTarget,
                jState.companyTarget,
                bState.stages || [],
            );
            if (currentWaypoints.length > 0 && truckCoords) {
                lastRecalcTime = Date.now();
                calculateRouteToWaypoints(currentWaypoints, false);
            }
        } else if (!routeActive && currentWaypoints.length > 0 && truckCoords) {
            const now = Date.now();
            if (now - lastRecalcTime >= 5000) {
                lastRecalcTime = now;
                calculateRouteToWaypoints(currentWaypoints, false);
            }
        }
    } else if (!hasActiveJob && currentJobKey !== "") {
        currentJobKey = "";
        currentWaypoints = [];
        clearRouteState();
    }

    if (routeActive) {
        updateRouteProgress();
    }
}

function emitSnapshot() {
    const snapshot: BridgeSnapshot = {
        ts: Date.now(),
        bridgeReady,
        wsConnected,
        gameConnected,
        paused,
        hasActiveJob,
        sourceCity,
        sourceCompany,
        destinationCity,
        destinationCompany,
        speedKmh,
        speedLimitKmh,
        fuelLiters,
        fuelCapacityLiters,
        fuelRangeKm,
        restStopMinutes,
        scale: currentScale,
        routeActive,
        routeRemainingKm,
        etaMinutes,
        rerouted: pendingReroutedFlag,
        arrived: pendingArrivedFlag,
        upcomingTurns: buildUpcomingTurns(),
    };
    pendingReroutedFlag = false;
    pendingArrivedFlag = false;

    try {
        process.stdout.write(JSON.stringify(snapshot) + "\n");
    } catch {
        process.exit(0);
    }
}

// --- WebSocket Telemetry Client ---
let socket: WebSocket | null = null;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

function connectTelemetryWs() {
    if (socket) return;
    try {
        const ws = new WebSocket(WS_URL);
        socket = ws;

        ws.on("open", () => {
            wsConnected = true;
            logErr(`Connected to telemetry WebSocket at ${WS_URL}`);
        });

        ws.on("message", (raw: WebSocket.RawData) => {
            try {
                const text = raw.toString("utf8");
                const packet = JSON.parse(text) as TelemetryPacket;
                if (packet && packet.truck && packet.common && packet.job) {
                    handleTelemetryPacket(packet);
                }
            } catch {
                // Ignore malformed packets
            }
        });

        ws.on("error", () => {
            // Handled by close event
        });

        ws.on("close", () => {
            wsConnected = false;
            gameConnected = false;
            socket = null;
            if (!reconnectTimer) {
                reconnectTimer = setTimeout(() => {
                    reconnectTimer = null;
                    connectTelemetryWs();
                }, 2000);
            }
        });
    } catch {
        wsConnected = false;
        socket = null;
        if (!reconnectTimer) {
            reconnectTimer = setTimeout(() => {
                reconnectTimer = null;
                connectTelemetryWs();
            }, 2000);
        }
    }
}

// --- Stdin Command Listener (from Python Controller) ---
function setupStdinCommands() {
    if (!process.stdin || process.stdin.isTTY) return;
    const rl = readline.createInterface({
        input: process.stdin,
        crlfDelay: Infinity,
    });
    rl.on("line", (line) => {
        const trimmed = line.trim();
        if (!trimmed) return;
        try {
            const msg = JSON.parse(trimmed) as { cmd?: string; mode?: string };
            if (msg.cmd === "recalculate") {
                if (currentWaypoints.length > 0 && truckCoords) {
                    lastRecalcTime = Date.now();
                    calculateRouteToWaypoints(currentWaypoints, true);
                }
            } else if (
                msg.cmd === "set_route_mode" &&
                (msg.mode === "best" ||
                    msg.mode === "shortest" ||
                    msg.mode === "scenic")
            ) {
                activeRouteMode = msg.mode;
                if (currentWaypoints.length > 0 && truckCoords) {
                    lastRecalcTime = Date.now();
                    calculateRouteToWaypoints(currentWaypoints, true);
                }
            } else if (msg.cmd === "shutdown") {
                process.exit(0);
            }
        } catch {
            // Ignore invalid JSON commands
        }
    });
    rl.on("close", () => {
        // Parent closed stdin -> exit cleanly to avoid orphan process
        process.exit(0);
    });
}

// --- Main ---
process.on("SIGINT", () => process.exit(0));
process.on("SIGTERM", () => process.exit(0));

loadMapAndGraphData();
setupStdinCommands();
connectTelemetryWs();
emitSnapshot();
setInterval(emitSnapshot, INTERVAL_MS);
