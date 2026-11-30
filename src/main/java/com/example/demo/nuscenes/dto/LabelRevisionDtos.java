package com.example.demo.nuscenes.dto;

import com.fasterxml.jackson.annotation.JsonProperty;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Positive;
import jakarta.validation.constraints.Size;
import java.time.OffsetDateTime;
import java.util.List;

public final class LabelRevisionDtos {
 private LabelRevisionDtos() {}

 public record RevisionList(List<RevisionSummary> revisions,int latestVersion) {}
 public record RevisionSummary(long jobId,String sceneName,int version,Integer baseVersion,OffsetDateTime createdAt,String note,int boxCount,int deletedCount) {}
 public record RevisionChange(long predictionId,String sampleToken,String action) {}
 public record RevisionDetail(RevisionSummary revision,long datasetId,String mappingName,String coordinateFrame,String scoreType,
   List<String> sampleTokens,List<Prediction> boxes,List<Long> deletedPredictionIds,List<RevisionChange> changes,List<AutoLabelDtos.Artifact> artifacts) {}
 public record SaveRequest(@Min(0) int baseVersion,@Min(0) int expectedLatestVersion,
   @NotNull @Size(max=10000) List<@Positive Long> deletedPredictionIds,@Size(max=500) String note) {}
 public record SavedRevision(RevisionSummary revision,int latestVersion) {}
 public record BlueprintRequest(@NotNull @Size(max=10000) List<@Positive Long> deletedPredictionIds,
   boolean showGt,boolean showPredictions,boolean showNames,Boolean showComparison) {}

 /** Internal Spring → AI request; browser clients never call the AI server directly. */
 public record AiBlueprintRequest(@JsonProperty("excluded_prediction_ids") List<Long> excludedPredictionIds,
   @JsonProperty("show_gt") boolean showGt,@JsonProperty("show_predictions") boolean showPredictions,
   @JsonProperty("show_names") boolean showNames,@JsonProperty("show_comparison") boolean showComparison) {}
 public record Prediction(long id,String sampleToken,int boxIndex,String detectionName,double centerX,double centerY,double centerZ,
   double sizeW,double sizeL,double sizeH,double rotationW,double rotationX,double rotationY,double rotationZ,
   double velocityX,double velocityY,double detectionScore,String attributeName) {}
}
