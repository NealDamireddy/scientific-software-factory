function result = analyze(standards, signal, factor)
result = interp1(standards(:,1), standards(:,2), signal, 'linear');
end