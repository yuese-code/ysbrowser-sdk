async () => {
  const canvas = new OffscreenCanvas(16, 16);
  const gl = canvas.getContext('webgl2') || canvas.getContext('webgl');
  if (!gl) throw new Error('WebGL unavailable');
  const debug = gl.getExtension('WEBGL_debug_renderer_info');
  const report = {
    renderer: debug ? gl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
    webglVertexAttributes: gl.getParameter(gl.MAX_VERTEX_ATTRIBS),
    precision: gl.getShaderPrecisionFormat(gl.FRAGMENT_SHADER, gl.HIGH_FLOAT).precision,
    extensions: gl.getSupportedExtensions().sort(),
  };
  if (!navigator.gpu) throw new Error('WebGPU unavailable');
  const adapter = await navigator.gpu.requestAdapter();
  if (!adapter) throw new Error('No adapter');
  report.info = {vendor: adapter.info.vendor, architecture: adapter.info.architecture,
    min: adapter.info.subgroupMinSize, max: adapter.info.subgroupMaxSize,
    fallback: adapter.info.isFallbackAdapter};
  report.features = [...adapter.features].sort();
  report.maxVertexAttributes = adapter.limits.maxVertexAttributes;
  report.maxStorageBuffersPerShaderStage = adapter.limits.maxStorageBuffersPerShaderStage;
  let rejected = false;
  try {
    const invalidAdapter = await navigator.gpu.requestAdapter();
    const invalid = await invalidAdapter.requestDevice({requiredLimits: {maxVertexAttributes: invalidAdapter.limits.maxVertexAttributes + 1}});
    invalid.destroy();
  } catch (_) { rejected = true; }
  report.overLimitRejected = rejected;
  const features = ['shader-f16', 'subgroups'].filter(f => adapter.features.has(f));
  const device = await adapter.requestDevice({requiredFeatures: features,
    requiredLimits: {maxVertexAttributes: adapter.limits.maxVertexAttributes}});
  try {
    report.deviceFeatures = [...device.features].sort();
    report.deviceVertexAttributes = device.limits.maxVertexAttributes;
    const output = device.createBuffer({size:128,usage:GPUBufferUsage.STORAGE|GPUBufferUsage.COPY_SRC});
    const readback = device.createBuffer({size:128,usage:GPUBufferUsage.COPY_DST|GPUBufferUsage.MAP_READ});
    const subgroup = features.includes('subgroups');
    const f16 = features.includes('shader-f16');
    const code = `${subgroup ? 'enable subgroups;' : ''} ${f16 ? 'enable f16;' : ''}
      @group(0) @binding(0) var<storage,read_write> values:array<u32>;
      @compute @workgroup_size(32) fn main(@builtin(local_invocation_index) i:u32
        ${subgroup ? ', @builtin(subgroup_size) n:u32' : ''}) {
          values[i] = ${subgroup ? (f16 ? 'u32(f16(n))' : 'n') : (f16 ? 'u32(f16(42.0))' : '42u')};
        }`;
    device.pushErrorScope('validation');
    const pipeline = await device.createComputePipelineAsync({layout:'auto',compute:{module:device.createShaderModule({code}),entryPoint:'main'}});
    const group = device.createBindGroup({layout:pipeline.getBindGroupLayout(0),entries:[{binding:0,resource:{buffer:output}}]});
    const encoder = device.createCommandEncoder();
    const pass=encoder.beginComputePass();pass.setPipeline(pipeline);pass.setBindGroup(0,group);pass.dispatchWorkgroups(1);pass.end();
    encoder.copyBufferToBuffer(output,0,readback,0,128);device.queue.submit([encoder.finish()]);
    await readback.mapAsync(GPUMapMode.READ);
    report.execution = [...new Set(new Uint32Array(readback.getMappedRange()))];
    readback.unmap();
    const error = await device.popErrorScope();
    if (error) throw new Error(error.message);
  } finally {device.destroy();}
  return report;
}
