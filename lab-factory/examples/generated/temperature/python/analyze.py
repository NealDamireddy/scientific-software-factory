def analyze(standards, signal, factor):
    temperature_c = interpolate(standards, signal)
    return temperature_c