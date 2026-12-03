"use client";

import { Line, OrbitControls, Stars } from "@react-three/drei";
import { Canvas, useFrame } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";

import type { Anomaly, Conjunction, PropagationResponse } from "@/lib/types";

const EARTH_RADIUS_KM = 6371.0;
const SCENE_SCALE = 1 / EARTH_RADIUS_KM;

interface EarthSceneProps {
  propagation: PropagationResponse | null;
  conjunctions: Conjunction[];
  anomalies: Anomaly[];
  timeIndex: number;
  focus: Conjunction | null;
}

type Point3 = [number, number, number];

function toScene(position: number[]): Point3 {
  return [
    position[0] * SCENE_SCALE,
    position[1] * SCENE_SCALE,
    position[2] * SCENE_SCALE,
  ];
}

function riskColor(level: string): string {
  if (level === "red") return "#ef4444";
  if (level === "amber") return "#f59e0b";
  return "#22c55e";
}

function CameraRig({ focus, controls }: { focus: Conjunction | null; controls: React.MutableRefObject<any> }) {
  const desiredPosition = useRef(new THREE.Vector3(0, 2.5, 7));
  const desiredTarget = useRef(new THREE.Vector3(0, 0, 0));

  useEffect(() => {
    if (!focus) {
      desiredPosition.current.set(0, 2.5, 7);
      desiredTarget.current.set(0, 0, 0);
      return;
    }
    const primary = new THREE.Vector3(...toScene(focus.primary_position_ecef_km));
    const secondary = new THREE.Vector3(...toScene(focus.secondary_position_ecef_km));
    const midpoint = primary.clone().add(secondary).multiplyScalar(0.5);
    const direction = midpoint.clone().normalize();
    desiredTarget.current.copy(midpoint);
    desiredPosition.current
      .copy(direction.multiplyScalar(3.4))
      .add(new THREE.Vector3(0.8, 1.2, 2.4));
  }, [focus]);

  useFrame((state, delta) => {
    const alpha = 1 - Math.exp(-delta * 3.5);
    state.camera.position.lerp(desiredPosition.current, alpha);
    if (controls.current) {
      controls.current.target.lerp(desiredTarget.current, alpha);
      controls.current.update();
    }
  });

  return null;
}

function SceneContent({ propagation, conjunctions, anomalies, timeIndex, focus }: EarthSceneProps) {
  const controls = useRef<any>(null);
  const safeIndex = Math.max(0, Math.min(Math.floor(timeIndex), (propagation?.times.length ?? 1) - 1));

  const redIds = useMemo(() => {
    const ids = new Set<number>();
    conjunctions
      .filter((item) => item.risk_level === "red")
      .forEach((item) => {
        ids.add(item.primary_norad_id);
        ids.add(item.secondary_norad_id);
      });
    return ids;
  }, [conjunctions]);

  const amberIds = useMemo(() => {
    const ids = new Set<number>();
    anomalies.filter((item) => item.severity !== "green").forEach((item) => ids.add(item.norad_id));
    conjunctions
      .filter((item) => item.risk_level === "amber")
      .forEach((item) => {
        ids.add(item.primary_norad_id);
        ids.add(item.secondary_norad_id);
      });
    return ids;
  }, [anomalies, conjunctions]);

  const primaryIds = useMemo(
    () => new Set(conjunctions.map((item) => item.primary_norad_id)),
    [conjunctions],
  );

  const orbitLines = useMemo(() => {
    if (!propagation) return [];
    const stride = Math.max(1, Math.floor(propagation.times.length / 140));
    return propagation.objects.map((object, objectIndex) => {
      const points: Point3[] = [];
      for (let i = 0; i < propagation.times.length; i += stride) {
        const sample = propagation.samples[i]?.[objectIndex];
        if (sample) points.push(toScene(sample));
      }
      const last = propagation.samples[propagation.samples.length - 1]?.[objectIndex];
      if (last) points.push(toScene(last));
      const color = redIds.has(object.norad_id)
        ? "#ef4444"
        : amberIds.has(object.norad_id)
          ? "#f59e0b"
          : primaryIds.has(object.norad_id)
            ? "#22c55e"
            : "#475569";
      return { id: object.norad_id, points, color };
    });
  }, [propagation, redIds, amberIds, primaryIds]);

  return (
    <>
      <color attach="background" args={["#030712"]} />
      <ambientLight intensity={0.65} />
      <directionalLight position={[5, 3, 5]} intensity={1.4} color="#bae6fd" />
      <pointLight position={[-6, -2, -4]} intensity={0.8} color="#7c3aed" />
      <Stars radius={80} depth={40} count={2500} factor={3} saturation={0} fade speed={0.4} />

      <mesh>
        <sphereGeometry args={[1, 64, 64]} />
        <meshStandardMaterial color="#0c4a6e" roughness={0.82} metalness={0.18} />
      </mesh>
      <mesh>
        <sphereGeometry args={[1.003, 48, 48]} />
        <meshBasicMaterial color="#38bdf8" wireframe transparent opacity={0.14} />
      </mesh>
      <mesh rotation={[Math.PI / 2, 0, 0]}>
        <torusGeometry args={[1.35, 0.003, 8, 120]} />
        <meshBasicMaterial color="#1d4ed8" transparent opacity={0.35} />
      </mesh>

      {orbitLines.map((orbit) => (
        <Line
          key={orbit.id}
          points={orbit.points}
          color={orbit.color}
          lineWidth={orbit.id === focus?.primary_norad_id || orbit.id === focus?.secondary_norad_id ? 2.2 : 0.8}
          transparent
          opacity={0.62}
        />
      ))}

      {propagation?.objects.map((object, objectIndex) => {
        const sample = propagation.samples[safeIndex]?.[objectIndex];
        if (!sample) return null;
        const color = redIds.has(object.norad_id)
          ? "#ef4444"
          : amberIds.has(object.norad_id)
            ? "#f59e0b"
            : primaryIds.has(object.norad_id)
              ? "#22c55e"
              : "#94a3b8";
        return (
          <mesh key={object.norad_id} position={toScene(sample)}>
            <sphereGeometry args={[0.018, 12, 12]} />
            <meshBasicMaterial color={color} />
          </mesh>
        );
      })}

      <OrbitControls
        ref={controls}
        enablePan
        enableZoom
        enableRotate
        minDistance={1.6}
        maxDistance={16}
        dampingFactor={0.08}
      />
      <CameraRig focus={focus} controls={controls} />
    </>
  );
}

export default function EarthScene(props: EarthSceneProps) {
  return (
    <Canvas camera={{ position: [0, 2.5, 7], fov: 45, near: 0.1, far: 200 }} dpr={[1, 2]}>
      <SceneContent {...props} />
    </Canvas>
  );
}